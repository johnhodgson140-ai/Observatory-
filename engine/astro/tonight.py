"""When it gets dark, what the Moon is doing, and what is worth looking at."""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from skyfield import almanac
from skyfield.searchlib import find_discrete

from engine.astro.catalogue import Catalogue, SkyObject
from engine.astro.sky import Sky

STEP = timedelta(minutes=10)
SUNSET = -50 / 60
# Powers in a weighted product, so being hopeless in one way cannot be hidden by the others.
WEIGHTS = {"height": 0.4, "brightness": 0.4, "moon": 0.2}
LANDMARKS = (("sunset", "sunrise", SUNSET), ("nautical_dusk", "nautical_dawn", -12.0),
             ("astronomical_dusk", "astronomical_dawn", -18.0))  # fmt: skip


@dataclass(frozen=True)
class Darkness:
    times: dict[str, datetime | None]
    dark_from: datetime | None
    dark_until: datetime | None


@dataclass(frozen=True)
class Pick:
    object: SkyObject
    score: float
    best_time: datetime
    best_altitude: float
    best_azimuth: float
    magnitude: float | None
    moon_separation: float | None
    reason: str


def _night(sky: Sky, noon: datetime, limit: float) -> tuple[datetime | None, datetime | None]:
    """When the Sun goes below `limit` and comes back, in the 24 hours after `noon`."""

    def below(t: Any) -> Any:
        return sky.sun_altitude(t) < limit

    below.step_days = 0.02  # type: ignore[attr-defined]
    t0 = sky.ts.from_datetime(noon)
    t1 = sky.ts.from_datetime(noon + timedelta(days=1))
    times, states = find_discrete(t0, t1, below)
    down = next((sky.to_datetime(t) for t, s in zip(times, states, strict=True) if s), None)
    up = next(
        (
            sky.to_datetime(t)
            for t, s in zip(times, states, strict=True)
            if not s and (down is None or sky.to_datetime(t) > down)
        ),
        None,
    )
    if len(times) == 0 and bool(below(t0)):
        return noon, noon + timedelta(days=1)  # polar night
    return down, up


def darkness(sky: Sky, at: datetime) -> Darkness:
    """The night in progress, or the next one."""
    t0 = sky.ts.from_datetime(at - timedelta(hours=25))
    noons = almanac.find_transits(sky.observer, sky.sun, t0, sky.ts.from_datetime(at))
    noon = sky.to_datetime(noons[-1])
    for _ in range(2):
        dark_from, dark_until = _night(sky, noon, sky.settings.dark_sun_altitude)
        times: dict[str, datetime | None] = {}
        for dusk, dawn, limit in LANDMARKS:
            times[dusk], times[dawn] = _night(sky, noon, limit)
        end = dark_until or times["sunrise"]
        if end is None or end > at:
            break
        noon += timedelta(days=1)
    return Darkness(times, dark_from, dark_until)


def _spread(obj: SkyObject) -> float:
    """Magnitudes lost because the light of a large faint object is spread out."""
    diffuse = obj.type in ("nebula", "galaxy", "supernova_remnant")
    if not diffuse or obj.size_arcmin is None or obj.size_arcmin <= 30:
        return 0.0
    return 2.5 * math.log10(obj.size_arcmin / 30)


def _reason(
    altitude: float, magnitude: float | None, spread: float, moon: float | None, glare: float
) -> str:
    place = "very high" if altitude >= 60 else "high" if altitude >= 35 else "fairly low"
    parts = [f"{place} at {altitude:.0f}°"]
    if magnitude is not None:
        if spread:
            parts.append(f"large and spread out, so fainter than its magnitude of {magnitude:.1f}")
        elif magnitude <= 1.5:
            parts.append(f"very bright (magnitude {magnitude:.1f})")
        elif magnitude <= 5:
            parts.append(f"visible without equipment in a dark sky (magnitude {magnitude:.1f})")
        else:
            parts.append(f"needs binoculars or a telescope (magnitude {magnitude:.1f})")
    if moon is not None:
        if glare < 0.1:
            parts.append("little or no moonlight")
        else:
            parts.append(f"{moon:.0f}° from a bright Moon")
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


def best_objects(sky: Sky, catalogue: Catalogue, start: datetime, end: datetime) -> list[Pick]:
    steps = max(int((end - start) / STEP), 1)
    moments = [start + (end - start) * i / steps for i in range(steps + 1)]
    t = sky.ts.from_datetimes(moments)
    here = sky.observer.at(t)
    moon = here.observe(sky.moon).apparent()
    moon_up = moon.altaz()[0].degrees > 0
    lit = sky.illumination(start + (end - start) / 2)
    settings = sky.settings
    picks: list[Pick] = []
    for obj in catalogue.objects:
        if obj.body == 10:
            continue
        if obj.dec is not None and 90 - abs(sky.latitude - obj.dec) < settings.minimum_altitude:
            continue  # never gets high enough from here
        magnitude = sky.magnitude(obj, start)
        is_moon = obj.body == 301
        if not is_moon and (magnitude is None or magnitude > settings.faintest_magnitude):
            continue
        seen = here.observe(sky.target(obj)).apparent()
        alt, az, _ = seen.altaz()
        height = np.sin(np.radians(np.clip(alt.degrees, 0, 90)))
        separations = None if is_moon else seen.separation_from(moon).degrees
        glare = np.zeros(len(moments))
        if separations is not None:
            glare = lit * moon_up * (1 - np.minimum(separations, 90) / 90)
        spread = _spread(obj)
        faintest = settings.faintest_magnitude + 0.5
        bright = 1.0
        if magnitude is not None:
            bright = float(np.clip((faintest - magnitude - spread) / faintest, 0, 1))
        scores = (
            height ** WEIGHTS["height"]
            * bright ** WEIGHTS["brightness"]
            * (1 - glare) ** WEIGHTS["moon"]
        )
        scores[alt.degrees < settings.minimum_altitude] = -1
        i = int(np.argmax(scores))
        if scores[i] < 0:
            continue
        altitude = float(alt.degrees[i])
        separation = None if separations is None else float(separations[i])
        moonlight = lit if separation is not None and moon_up[i] else 0.0
        picks.append(
            Pick(
                object=obj,
                score=round(float(scores[i]), 3),
                best_time=moments[i],
                best_altitude=altitude,
                best_azimuth=float(az.degrees[i]) % 360,
                magnitude=magnitude,
                moon_separation=separation,
                reason=_reason(altitude, magnitude, spread, separation, moonlight),
            )
        )
    picks.sort(key=lambda p: -p.score)
    chosen: list[Pick] = []
    stars = 0
    for pick in picks:
        if pick.object.type == "star":
            if stars >= settings.tonight_max_stars:
                continue
            stars += 1
        chosen.append(pick)
    return chosen[: settings.tonight_limit]
