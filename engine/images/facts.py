"""What a photo's file and name say about it. Nothing is guessed: unknown means None."""

import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from PIL import ExifTags, Image

from engine import clock
from engine.astro.catalogue import Catalogue, SkyObject, normalise

MICRO = "MicroObservatory"
OPEN = "telescope.org"
# Credit line and terms, for telescopes that lend their time to the public.
TERMS = {
    MICRO: (
        "MicroObservatory, Center for Astrophysics | Harvard & Smithsonian",
        "Copyright Smithsonian Institution. All rights reserved",
    ),
    OPEN: (
        "telescope.org, The Open University",
        "For personal, non-commercial use only",
    ),
}
# MicroObservatory's names: 12 letters of the object at most, then the UTC time as YYMMDDHHMMSS.
MICRO_NAME = re.compile(r"([A-Za-z][\w+.-]{0,11}?)(\d{12})", re.ASCII)
CAMERAS = re.compile(r"(img|dsc|pxl|vid|mvimg|dji|gopr)[_-]?", re.IGNORECASE)
FILTERS = ("FILTER", "FILTER1", "FILTNAM", "FILT-NAM")


@dataclass
class Facts:
    taken_at: str | None = None
    taken_from: str | None = None  # "file" or "file_name"
    telescope: str | None = None
    instrument: str | None = None
    filters: str | None = None
    exposure_seconds: float | None = None
    object: str | None = None  # the catalogue's name for it
    object_from: str | None = None  # "file" or "file_name" or "folder"
    object_text: str | None = None  # the words in the file, when they match nothing

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def words(value: Any) -> str | None:
    """A short, clean piece of text from a header, or None."""
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        return None
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
    return text[:100] or None


def sensible(at: datetime) -> str | None:
    """Reject impossible dates, such as a camera whose clock was never set."""
    if datetime(1900, 1, 1, tzinfo=UTC) <= at <= clock.now() + timedelta(days=1):
        return clock.iso(at)
    return None


def fits_time(header: dict[str, Any]) -> str | None:
    """FITS times are UTC unless TIMESYS says otherwise. A date without a time is not enough."""
    if str(header.get("TIMESYS", "UTC")).strip().upper() not in ("UTC", "UT", "GMT", ""):
        return None
    day = str(header.get("DATE-OBS", "")).strip()
    if "T" not in day:
        time = header.get("TIME-OBS") or header.get("UT") or header.get("UTC")
        day = f"{day}T{str(time).strip()}" if time else ""
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?Z?", day):
        return None
    try:
        return sensible(datetime.fromisoformat(day.rstrip("Z")[:26]).replace(tzinfo=UTC))
    except ValueError:
        return None


def from_fits(header: dict[str, Any], facts: Facts) -> None:
    if at := fits_time(header):
        facts.taken_at, facts.taken_from = at, "file"
    facts.telescope = words(header.get("TELESCOP")) or words(header.get("OBSERVAT"))
    facts.instrument = words(header.get("INSTRUME"))
    facts.filters = next((t for f in FILTERS if (t := words(header.get(f)))), None)
    facts.object_text = words(header.get("OBJECT"))
    seconds = header.get("EXPTIME", header.get("EXPOSURE"))
    if isinstance(seconds, int | float) and 0 < seconds < 1e6:
        facts.exposure_seconds = round(float(seconds), 3)


def from_picture(picture: Image.Image, zone: str, facts: Facts) -> None:
    """Cameras write local time. The zone is in newer files, otherwise it is the owner's own."""
    try:
        exif = picture.getexif()
        inner = exif.get_ifd(ExifTags.IFD.Exif)
    except Exception:  # damaged EXIF is common, and the picture itself may be fine
        return
    make, model = words(exif.get(ExifTags.Base.Make)), words(exif.get(ExifTags.Base.Model))
    facts.instrument = model if model and make and make in model else (
        " ".join(t for t in (make, model) if t) or None
    )  # fmt: skip
    try:
        seconds = float(inner.get(ExifTags.Base.ExposureTime, 0))
        if 0 < seconds < 1e6:
            facts.exposure_seconds = round(seconds, 6)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    try:
        text = str(inner[ExifTags.Base.DateTimeOriginal]).strip("\0 ")
        local = datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
        offset = str(inner.get(ExifTags.Base.OffsetTimeOriginal, "")).strip("\0 ")
        if re.fullmatch(r"[+-]\d\d:\d\d", offset):
            at = datetime.fromisoformat(f"{local.isoformat()}{offset}")
        else:
            at = local.replace(tzinfo=ZoneInfo(zone))
        if done := sensible(at.astimezone(UTC)):
            facts.taken_at, facts.taken_from = done, "file"
    except (KeyError, ValueError, OverflowError):
        pass


def squash(text: str) -> str:
    """Run-together lower case. 'M-31', 'Messier 31' and 'm31' become the same."""
    out = re.sub(r"[^a-z0-9+]", "", normalise(text))
    return re.sub(r"^messier(?=\d)", "m", out)


def guess(catalogue: Catalogue, stem: str, *, cut_short: bool) -> SkyObject | None:
    """The one object that a run-together name such as OrionNebulaM means, or None."""
    wanted = squash(stem)
    if len(wanted) < 2:
        return None
    found: dict[str, SkyObject] = {}
    for obj in catalogue.objects:
        numbers = [squash(d) for d in obj.designations]
        for label in (squash(t) for t in (obj.name, *obj.designations, *obj.aliases)):
            rest = wanted.removeprefix(label)
            # "ngc3031m81" is one label followed by another. "orionnebulam" is the same, cut short.
            # "m82irregular" is a number followed by a description.
            both = label and rest != wanted and (
                not rest or rest in numbers
                or (cut_short and any(n.startswith(rest) for n in numbers))
                or (label in numbers and re.fullmatch(r"[a-z]{4,}", rest))
            )  # fmt: skip
            if both or (cut_short and len(wanted) >= 8 and label.startswith(wanted)):
                found[obj.name] = obj
    return next(iter(found.values())) if len(found) == 1 else None


def from_name(stem: str, facts: Facts, catalogue: Catalogue) -> None:
    """Fills gaps from the file's name."""
    match = MICRO_NAME.fullmatch(stem)
    text, cut_short = stem, False
    if match and not CAMERAS.fullmatch(match[1]):
        try:
            at = sensible(datetime.strptime(match[2], "%y%m%d%H%M%S").replace(tzinfo=UTC))
        except ValueError:
            at = None
        if at and at > "1995":
            text, cut_short = match[1], len(match[1]) >= 12
            # Its telescopes have first names, such as Annie, so the header alone is not clear.
            facts.telescope = MICRO
            facts.taken_at, facts.taken_from = at, "file_name"
    if facts.object is None and (obj := guess(catalogue, text, cut_short=cut_short)):
        facts.object, facts.object_from = obj.name, "file_name"


def known_telescope(text: str | None) -> str | None:
    """Which of the public telescopes this is, if it is one."""
    name = (text or "").casefold()
    if "microobservatory" in name.replace(" ", ""):
        return MICRO
    if re.search(r"\b(coast|pirate|telescope\.org)\b", name):
        return OPEN
    return None
