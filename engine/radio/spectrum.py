"""Read an e-CALLISTO file and draw it. No network and no database, so it is easy to test."""

import io
import math
import re
import threading
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from astropy.io import fits
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.dates import DateFormatter, MinuteLocator, date2num
from matplotlib.figure import Figure

FILE_NAME = re.compile(r"([A-Za-z0-9-]{2,40})_(\d{8})_(\d{6})_(\d{2})\.fit\.gz")
MAX_UNPACKED = 30_000_000
MAX_CELLS = 10_000_000
MAX_LENGTH = timedelta(minutes=20)

SURFACE, INK, SOFT_INK = "#191919", "#efefef", "#9c9c9c"
# One hue, from the background up to nearly white. The quiet sky fades away.
BRIGHTNESS = LinearSegmentedColormap.from_list(
    "brightness", [SURFACE, "#0e3d7e", "#2370cd", "#6aabf1", "#cce3fd", "#ffffff"]
)
_drawing = threading.Lock()  # Matplotlib is not safe to use from two threads


@dataclass(frozen=True)
class FileName:
    station: str
    receiver: str
    start: datetime

    @property
    def stream(self) -> str:
        return f"{self.station}_{self.receiver}"


@dataclass(frozen=True)
class Spectrum:
    name: FileName
    started_at: datetime
    seconds: np.ndarray[Any, Any]  # after started_at, rising
    mhz: np.ndarray[Any, Any]  # rising, each one once
    data: np.ndarray[Any, Any]  # [frequency, time], 0 to 255
    lat: float | None
    lon: float | None

    @property
    def ended_at(self) -> datetime:
        step = float(np.median(np.diff(self.seconds)))
        return self.started_at + timedelta(seconds=float(self.seconds[-1]) + step)


def read_name(name: str) -> FileName:
    match = FILE_NAME.fullmatch(name)
    if not match:
        raise ValueError("not an e-CALLISTO file name")
    start = datetime.strptime(match[2] + match[3], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    return FileName(match[1], match[4], start)


def unpack(body: bytes) -> bytes:
    """Un-gzip, but never let a small file unfold into a huge one."""
    unzip = zlib.decompressobj(wbits=31)
    try:
        out = unzip.decompress(body, MAX_UNPACKED)
    except zlib.error as exc:
        raise ValueError("not a gzip file") from exc
    if unzip.unconsumed_tail:
        raise ValueError("too big when unpacked")
    if not unzip.eof:
        raise ValueError("the file is incomplete")
    return out


def _start(header: Any, name: FileName) -> datetime:
    """The header's time is the exact one. Some stations write it wrongly, so check it."""
    text = f"{header.get('DATE-OBS')} {header.get('TIME-OBS')}".replace("/", "-")
    try:
        start = datetime.fromisoformat(text)
    except ValueError:
        return name.start
    start = start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
    if abs(start - name.start) > timedelta(minutes=2):
        raise ValueError("the times in the file and in its name disagree")
    return start


def _place(header: Any) -> tuple[float | None, float | None]:
    """Latitude and longitude have separate N/S and E/W fields, and 0, 0 means not filled in."""
    try:
        lat, lon = float(header["OBS_LAT"]), float(header["OBS_LON"])
        north, east = str(header["OBS_LAC"]).strip().upper(), str(header["OBS_LOC"]).strip().upper()
    except (KeyError, ValueError, TypeError):
        return None, None
    if north not in ("N", "S") or east not in ("E", "W") or (lat == 0 and lon == 0):
        return None, None
    lat = -abs(lat) if north == "S" else lat
    lon = -abs(lon) if east == "W" else lon
    if not (math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180):
        return None, None
    return round(lat, 4), round(lon, 4)


def read_spectrum(name: str, body: bytes) -> Spectrum:
    """Raises ValueError for anything that is not a sound e-CALLISTO file."""
    parsed = read_name(name)
    raw = unpack(body)
    try:
        with fits.open(io.BytesIO(raw), memmap=False, lazy_load_hdus=False) as parts:
            header = parts[0].header
            if header.get("NAXIS") != 2 or header["NAXIS1"] * header["NAXIS2"] > MAX_CELLS:
                raise ValueError("unexpected picture size")
            data = np.array(parts[0].data)
            table = parts[1].data
            seconds = np.array(table["TIME"][0], dtype=float).ravel()
            mhz = np.array(table["FREQUENCY"][0], dtype=float).ravel()
    except ValueError:
        raise
    except Exception as exc:  # astropy fails in many different ways on damaged files
        raise ValueError(f"not a readable FITS file ({type(exc).__name__})") from exc
    if data.shape != (len(mhz), len(seconds)) or len(mhz) < 10 or len(seconds) < 10:
        raise ValueError("the axes do not match the picture")
    if not np.isfinite(seconds).all() or not np.isfinite(mhz).all() or mhz.min() <= 0:
        raise ValueError("an axis has impossible values")
    if (np.diff(seconds) <= 0).any() or seconds[0] < 0:
        raise ValueError("time does not run forwards")
    if seconds[-1] > MAX_LENGTH.total_seconds():
        raise ValueError("longer than expected")
    if data.min() < 0 or data.max() > 255:
        raise ValueError("values outside 0 to 255")
    data = data.astype(np.uint8)
    # Low to high, and where a frequency was measured twice, keep the brighter value. This is
    # also what FlareSense was trained on.
    order = np.argsort(mhz, kind="stable")
    mhz, first = np.unique(mhz[order], return_index=True)
    data = np.maximum.reduceat(data[order], first, axis=0)
    lat, lon = _place(header)
    return Spectrum(parsed, _start(header, parsed), seconds, mhz, data, lat, lon)


def above_quiet(spectrum: Spectrum) -> np.ndarray[Any, Any]:
    """Take each frequency's usual level away, so steady interference does not hide a burst."""
    data = spectrum.data.astype(np.float32)
    level: np.ndarray[Any, Any] = data - np.median(data, axis=1, keepdims=True)
    return level


def _edges(middles: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    half = np.diff(middles) / 2
    return np.concatenate(
        ([middles[0] - half[0]], middles[:-1] + half, [middles[-1] + half[-1]])
    )  # fmt: skip


def draw(spectrum: Spectrum) -> bytes:
    """A PNG with labelled axes."""
    with _drawing:
        out = io.BytesIO()
        plot(spectrum).savefig(out, format="png")
        return out.getvalue()


def plot(spectrum: Spectrum) -> Figure:
    level = above_quiet(spectrum)
    seconds = spectrum.seconds
    # Average neighbours instead of skipping them, so a one-second burst cannot vanish.
    step = max(1, math.ceil(level.shape[1] / 1200))
    whole = level.shape[1] // step * step
    level = level[:, :whole].reshape(level.shape[0], -1, step).mean(axis=2)
    seconds = seconds[:whole:step] + (seconds[step - 1] - seconds[0]) / 2

    origin = date2num(spectrum.started_at)
    top = max(float(np.percentile(level, 99.7)), 10.0)
    name = spectrum.name
    figure = Figure(figsize=(12, 5), dpi=125, facecolor=SURFACE, layout="constrained")
    FigureCanvasAgg(figure)
    axes = figure.add_subplot(facecolor=SURFACE)
    image = axes.pcolormesh(
        origin + _edges(seconds) / 86400, _edges(spectrum.mhz), level,
        cmap=BRIGHTNESS, vmin=0, vmax=top, rasterized=True,
    )  # fmt: skip
    axes.xaxis.set_major_locator(MinuteLocator(byminute=range(0, 60, 3), tz=UTC))
    axes.xaxis.set_major_formatter(DateFormatter("%H:%M", tz=UTC))
    axes.set_xlabel("Time (UTC)", color=SOFT_INK)
    axes.set_ylabel("Frequency (MHz)", color=SOFT_INK)
    axes.set_title(
        f"{name.station}, receiver {name.receiver}: "
        f"{spectrum.started_at.day} {spectrum.started_at:%B %Y}",
        loc="left", color=INK, fontsize=13,
    )  # fmt: skip
    bar = figure.colorbar(image, ax=axes, pad=0.01, fraction=0.03)
    bar.set_label("Above the usual level (receiver units)", color=SOFT_INK)
    bar.outline.set_visible(False)
    for part in (axes, bar.ax):
        part.tick_params(colors=SOFT_INK)
        part.spines[:].set_visible(False)
    return figure
