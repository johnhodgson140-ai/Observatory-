"""Which big observatories have a good view of something now. Suggestions only."""

import json
import math
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files
from typing import Any

from pydantic import BaseModel
from skyfield.api import wgs84

LOWEST = 15.0  # degrees. Few big telescopes point lower
DARK, FULLY_DARK = -12.0, -18.0
UNKNOWN_CLOUD = 0.5


class Observatory(BaseModel):
    code: str
    name: str
    place: str
    lat: float
    lon: float
    elevation_m: float


@dataclass(frozen=True)
class View:
    site: Observatory
    altitude: float
    sun_altitude: float
    cloud: float | None
    possible: bool
    score: float
    reasons: list[str]


def load_sites() -> list[Observatory]:
    text = files("engine.astro.data").joinpath("observatories.json").read_text("utf-8")
    return [Observatory.model_validate(row) for row in json.loads(text)]


def judge(
    site: Observatory, name: str, altitude: float, sun: float, cloud: float | None, *, is_sun: bool
) -> View:
    """Height, darkness and cloud multiplied, so one bad part spoils the whole."""
    high = altitude >= LOWEST
    dark = is_sun or sun <= DARK
    height = max(math.sin(math.radians(altitude)), 0.0)
    night = 1.0 if is_sun or sun <= FULLY_DARK else 0.7
    clear = UNKNOWN_CLOUD if cloud is None else 1 - cloud / 100
    if altitude < 0:
        reasons = [f"{name} is below the horizon"]
    else:
        reasons = [f"{name} is {altitude:.0f}° up" + ("" if high else ", which is too low")]
    if not is_sun:
        reasons.append(
            "the sky is fully dark" if sun <= FULLY_DARK
            else "the sky is nearly dark" if dark
            else "it is twilight there" if sun < 0
            else "it is daytime there"
        )  # fmt: skip
    reasons.append(
        "no cloud forecast is available" if cloud is None else f"{cloud:.0f}% cloud is forecast"
    )
    possible = high and dark
    score = round(height * night * clear, 2) if possible else 0.0
    return View(site, altitude, sun, cloud, possible, score, reasons)


def look(
    sites: list[Observatory], ts: Any, eph: Any, target: Any, at: datetime
) -> list[tuple[Observatory, float, float]]:
    """Altitude of the target and of the Sun, at every site."""
    t = ts.from_datetime(at)
    out = []
    for site in sites:
        here = (eph[399] + wgs84.latlon(site.lat, site.lon, elevation_m=site.elevation_m)).at(t)
        heights = [
            float(here.observe(body).apparent().altaz()[0].degrees) for body in (target, eph[10])
        ]
        out.append((site, heights[0], heights[1]))
    return out
