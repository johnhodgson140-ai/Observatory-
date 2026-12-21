"""Small JPEG copies for showing on screen. The originals are only ever read."""

import gzip
import io
import warnings
import zlib
from typing import Any

import numpy as np
from astropy.io import fits
from PIL import Image, ImageChops, ImageOps

SIDE = 1600  # pixels, the longest side of a preview
MOST_PIXELS = 120_000_000
MOST_JPEG_PIXELS = 500_000_000  # JPEGs can be opened at a fraction of their size
MOST_BYTES = 300_000_000

# Pillow's own limit is too low for Hubble's mosaics. `open_picture` has stricter checks.
Image.MAX_IMAGE_PIXELS = None


def unzip(body: bytes) -> bytes:
    """Undo gzip, stopping if the contents turn out to be enormous."""
    if not body.startswith(b"\x1f\x8b"):
        return body
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as handle:
            out = handle.read(MOST_BYTES + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise ValueError("damaged gzip file") from exc
    if len(out) > MOST_BYTES:
        raise ValueError("too large when unpacked")
    return out


def open_picture(body: bytes) -> Image.Image:
    """Open a JPEG, PNG, GIF or TIFF. Nothing is decoded until its size has been checked."""
    try:
        picture = Image.open(io.BytesIO(body), formats=["JPEG", "PNG", "GIF", "TIFF"])
        width, height = picture.size
        if width * height > (MOST_JPEG_PIXELS if picture.format == "JPEG" else MOST_PIXELS):
            raise ValueError("the picture has too many pixels")
        return picture
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("not a picture that can be read") from exc


def shrink(picture: Image.Image, *, trim: bool = False) -> bytes:
    """A JPEG no larger than SIDE. It has no metadata, so it cannot give away a place."""
    try:
        picture.draft("RGB", (SIDE, SIDE))
        picture.load()
        if picture.mode.startswith("I") or picture.mode == "F":
            picture = stretched(np.asarray(picture, dtype="f4"))
        picture = ImageOps.exif_transpose(picture)
        if "A" in picture.getbands() or "transparency" in picture.info:
            picture = picture.convert("RGBA")
            black = Image.new("RGBA", picture.size, "black")
            picture = Image.alpha_composite(black, picture)
        if picture.mode != "L":
            picture = picture.convert("RGB")
        if trim:
            picture = trimmed(picture)
        picture.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=88)
        return out.getvalue()
    except (OSError, SyntaxError, IndexError, zlib.error) as exc:
        raise ValueError("the picture is damaged") from exc


def trimmed(picture: Image.Image) -> Image.Image:
    """Archive pictures often sit in a large empty white area. Cut that away."""
    grey = picture.convert("L")
    # JPEG makes the white slightly uneven, so anything nearly white counts as empty.
    marks = ImageChops.invert(grey).point([0] * 13 + [255] * 243)
    box = marks.getbbox()
    return picture.crop(box) if box else picture


def stretched(data: Any) -> Image.Image:
    """Brighten faint parts, as astronomers do. [height, width] or [3, height, width]."""
    planes = data if data.ndim == 3 else data[None]
    step = max(1, max(planes.shape[1:]) // SIDE)
    height, width = (n // step * step for n in planes.shape[1:])
    done = []
    for plane in planes:
        small = plane[:height, :width].astype("f4")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # blocks with no data at all
            blocks = small.reshape(height // step, step, width // step, step)
            small = np.nanmean(np.where(np.isfinite(blocks), blocks, np.nan), axis=(1, 3))
        good = small[np.isfinite(small)]
        if good.size == 0:
            raise ValueError("the file has no picture in it")
        low, high = np.percentile(good, [5, 99.7])
        if high <= low:
            low, high = float(good.min()), float(good.max())
        spread = (high - low) or 1.0
        level = np.clip((np.nan_to_num(small, nan=low) - low) / spread, 0, 1)
        done.append((np.arcsinh(level * 10) / np.arcsinh(10) * 255).astype("u1"))
    if len(done) == 3:
        return Image.fromarray(np.dstack(done))
    return Image.fromarray(done[0])


def read_fits(body: bytes) -> tuple[dict[str, Any], Image.Image]:
    """The header, and the first picture in the file, the right way up."""
    try:
        with (
            warnings.catch_warnings(),
            fits.open(io.BytesIO(unzip(body)), memmap=False, lazy_load_hdus=True) as parts,
        ):
            warnings.simplefilter("ignore")
            for part in parts:
                axes = part.header.get("NAXIS", 0)
                if part.is_image and axes in (2, 3):
                    break
            else:
                raise ValueError("the FITS file has no picture in it")
            size = int(np.prod([part.header[f"NAXIS{n + 1}"] for n in range(axes)]))
            if size > MOST_PIXELS:
                raise ValueError("the picture has too many pixels")
            data = np.asarray(part.data)
            if data.ndim == 3 and data.shape[0] != 3:
                data = data[0]
            header = {}
            for source in (part.header, parts[0].header):
                for key in source:
                    if key and key not in header and key not in ("COMMENT", "HISTORY"):
                        header[key] = source[key]
            # FITS counts rows from the bottom.
            return header, stretched(data[..., ::-1, :])
    except ValueError:
        raise
    except Exception as exc:  # Astropy raises many kinds of error for damaged files
        raise ValueError(f"not a FITS file that can be read ({type(exc).__name__})") from exc
