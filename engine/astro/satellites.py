"""Where satellites are, and when they can be seen from here."""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from skyfield.api import EarthSatellite, wgs84

from engine.collectors.celestrak import Orbit

# How long an orbit can be trusted. Air drag changes low orbits quickly, and high ones hardly.
LOW_ORBIT_TURNS = 11.25  # turns a day, about 2000 km up
TRUST_LOW = timedelta(days=3)
TRUST_HIGH = timedelta(days=14)
SAMPLE = timedelta(seconds=5)


@dataclass(frozen=True)
class Place:
    time: datetime
    lat: float
    lon: float
    altitude_km: float
    speed_km_s: float
    sunlit: bool


@dataclass(frozen=True)
class Point:
    time: datetime
    altitude: float
    azimuth: float


@dataclass(frozen=True)
class Pass:
    start: Point
    highest: Point
    end: Point
    enters_shadow: bool
    leaves_shadow: bool


def is_low(orbit: Orbit) -> bool:
    return orbit.mean_motion >= LOW_ORBIT_TURNS


def is_stale(orbit: Orbit, at: datetime) -> bool:
    limit = TRUST_LOW if is_low(orbit) else TRUST_HIGH
    return abs(at - orbit.epoch) > limit


class Satellites:
    def __init__(self, ts: Any, eph: Any) -> None:
        self.ts = ts
        self.eph = eph
        self._made: dict[tuple[int, datetime], Any] = {}

    def _satellite(self, orbit: Orbit) -> Any:
        key = (orbit.norad_id, orbit.epoch)
        if key not in self._made:
            if len(self._made) > 20_000:
                self._made.clear()
            # The sgp4 library refuses numbers above 339999. It only uses the number as a label,
            # so it gets 0, and the real one is kept in `orbit`.
            fields = {**orbit.fields, "NORAD_CAT_ID": "0"}
            self._made[key] = EarthSatellite.from_omm(self.ts, fields)
        return self._made[key]

    def places(self, orbit: Orbit, times: list[datetime]) -> list[Place]:
        """Leaves out any moment the orbit cannot describe, such as after it has come down."""
        at = self._satellite(orbit).at(self.ts.from_datetimes(times))
        spot = wgs84.geographic_position_of(at)
        speed = np.linalg.norm(at.velocity.km_per_s, axis=0)
        lit = at.is_sunlit(self.eph)
        out = []
        for i, when in enumerate(times):
            lat = float(spot.latitude.degrees[i])
            lon = float(spot.longitude.degrees[i])
            height = float(spot.elevation.km[i])
            if math.isfinite(lat + lon + height) and height > 80:
                lon = (lon + 180) % 360 - 180
                out.append(Place(when, lat, lon, height, float(speed[i]), bool(lit[i])))
        return out

    def passes(
        self,
        orbit: Orbit,
        observer: tuple[float, float, float],
        start: datetime,
        end: datetime,
        minimum_altitude: float,
        dark_sun_altitude: float,
    ) -> list[Pass]:
        """Only the parts I could see: high enough, lit by the Sun, and my sky dark.

        Low orbits only. Higher satellites are too faint to see, and many never rise or set.
        """
        if not is_low(orbit):
            return []
        satellite = self._satellite(orbit)
        latitude, longitude, elevation = observer
        here = wgs84.latlon(latitude, longitude, elevation_m=elevation)
        times, kinds = satellite.find_events(
            here,
            self.ts.from_datetime(start - timedelta(minutes=30)),
            self.ts.from_datetime(end),
            altitude_degrees=minimum_altitude,
        )
        found = []
        rise: datetime | None = None
        for time, kind in zip(times, kinds, strict=True):
            when = time.utc_datetime()
            if kind == 0:
                rise = when
            elif kind == 2 and rise is not None:
                if when > start:
                    seen = self._visible_part(satellite, here, max(rise, start), when,
                                              dark_sun_altitude)  # fmt: skip
                    if seen:
                        found.append(seen)
                rise = None
        return found

    def _visible_part(
        self, satellite: Any, here: Any, rise: datetime, down: datetime, dark: float
    ) -> Pass | None:
        steps = max(math.ceil((down - rise) / SAMPLE), 2)
        moments = [rise + (down - rise) * i / steps for i in range(steps + 1)]
        t = self.ts.from_datetimes(moments)
        sun = (self.eph["earth"] + here).at(t).observe(self.eph["sun"]).apparent().altaz()[0]
        sunlit = satellite.at(t).is_sunlit(self.eph)
        good = sunlit & (sun.degrees <= dark)
        best: tuple[int, int] | None = None
        first: int | None = None
        for i, seen in enumerate([*good, False]):
            if seen and first is None:
                first = i
            elif not seen and first is not None:
                if best is None or i - 1 - first > best[1] - best[0]:
                    best = (first, i - 1)
                first = None
        if best is None or best[1] - best[0] < 2:  # less than about 10 seconds
            return None
        alt, az, _ = (satellite - here).at(t).altaz()
        top = best[0] + int(np.argmax(alt.degrees[best[0] : best[1] + 1]))

        def point(i: int) -> Point:
            return Point(moments[i], float(alt.degrees[i]), float(az.degrees[i]) % 360)

        return Pass(
            start=point(best[0]),
            highest=point(top),
            end=point(best[1]),
            enters_shadow=best[1] < steps and not bool(sunlit[best[1] + 1]),
            leaves_shadow=best[0] > 0 and not bool(sunlit[best[0] - 1]),
        )
