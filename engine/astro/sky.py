"""Positions, rise and set times, and whether something can sensibly be looked at."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from skyfield import almanac
from skyfield.api import Star, load, load_constellation_map, load_file, position_of_radec, wgs84
from skyfield.magnitudelib import planetary_magnitude

from engine import clock
from engine.astro.catalogue import SkyObject
from engine.config import Config

# Air bends light, so an object on the horizon is really about 34 arcminutes below it.
REFRACTION = -34 / 60
SUN_MAGNITUDE = -26.7
SEARCH = timedelta(days=2)
SUN_WARNING = (
    "This is close to the Sun. Never point a camera, telescope or binoculars there: "
    "it can blind you instantly and destroy equipment."
)


def sun_height(eph: Any, ts: Any, lat: float, lon: float, at: datetime) -> float:
    """Height of the Sun above any place on Earth, in degrees, without bending by air."""
    seen = (eph[399] + wgs84.latlon(lat, lon)).at(ts.from_datetime(at)).observe(eph[10])
    return float(seen.apparent().altaz()[0].degrees)


@dataclass(frozen=True)
class Position:
    ra: float
    dec: float
    altitude: float
    azimuth: float
    distance_au: float | None


@dataclass(frozen=True)
class Report:
    at: datetime
    position: Position
    above_horizon: bool
    dark_enough: bool
    sun_altitude: float
    sun_separation: float
    moon_separation: float | None
    moon_illumination: float
    magnitude: float | None
    next_rise: datetime | None
    next_highest: datetime | None
    highest_altitude: float | None
    next_set: datetime | None
    pattern: str
    near_sun: bool


def target_of(eph: Any, obj: SkyObject) -> Any:
    if obj.body is not None:
        return eph[obj.body]
    if obj.ra is None or obj.dec is None:
        raise ValueError(f"{obj.name} has no position")
    return Star(
        ra_hours=obj.ra / 15,
        dec_degrees=obj.dec,
        ra_mas_per_year=obj.pm_ra,
        dec_mas_per_year=obj.pm_dec,
    )


class Sky:
    """All calculations for one observing place. Safe to share between threads."""

    def __init__(self, ephemeris: Path, config: Config) -> None:
        loc = config.location
        if loc.latitude is None or loc.longitude is None:
            raise ValueError("a location is needed")
        self.settings = config.sky
        self.latitude = loc.latitude
        self.ts = load.timescale(builtin=True)
        self.constellation_at = load_constellation_map()
        self.eph = load_file(str(ephemeris))
        self.sun = self.eph[10]
        self.moon = self.eph[301]
        place = wgs84.latlon(loc.latitude, loc.longitude, elevation_m=loc.elevation_m)
        self.observer = self.eph[399] + place

    def target(self, obj: SkyObject) -> Any:
        return target_of(self.eph, obj)

    def position(self, obj: SkyObject, at: datetime) -> Position:
        """ICRS position as seen from the observing place, with airless altitude."""
        seen = self.observer.at(self.ts.from_datetime(at)).observe(self.target(obj))
        ra, dec, distance = seen.radec()
        alt, az, _ = seen.apparent().altaz()
        return Position(
            ra=float(ra._degrees) % 360,
            dec=float(dec.degrees),
            altitude=float(alt.degrees),
            azimuth=float(az.degrees) % 360,
            distance_au=float(distance.au) if obj.body is not None else None,
        )

    def constellation(self, position: Position) -> str:
        place = position_of_radec(position.ra / 15, position.dec)
        return str(self.constellation_at(place))

    def _crossing(self, search: Any, obj: SkyObject, at: datetime) -> datetime | None:
        t0, t1 = self.ts.from_datetime(at), self.ts.from_datetime(at + SEARCH)
        times, real = search(self.observer, self.target(obj), t0, t1)
        for time, crosses in zip(times, real, strict=True):
            if crosses:
                return self.to_datetime(time)
        return None

    def next_rise(self, obj: SkyObject, at: datetime) -> datetime | None:
        return self._crossing(almanac.find_risings, obj, at)

    def next_set(self, obj: SkyObject, at: datetime) -> datetime | None:
        return self._crossing(almanac.find_settings, obj, at)

    def next_highest(self, obj: SkyObject, at: datetime) -> datetime | None:
        t0, t1 = self.ts.from_datetime(at), self.ts.from_datetime(at + SEARCH)
        times = almanac.find_transits(self.observer, self.target(obj), t0, t1)
        return self.to_datetime(times[0]) if len(times) else None

    @staticmethod
    def to_datetime(time: Any) -> datetime:
        value: datetime = time.utc_datetime()
        return value

    def horizon(self, obj: SkyObject) -> float:
        """Altitude of the centre at the moment the top edge appears."""
        if obj.body == 10:
            return REFRACTION - 16 / 60
        if obj.body == 301:
            return REFRACTION - 15.5 / 60
        return REFRACTION

    def sun_altitude(self, times: Any) -> Any:
        alt, _, _ = self.observer.at(times).observe(self.sun).apparent().altaz()
        return alt.degrees

    def illumination(self, at: datetime) -> float:
        t = self.ts.from_datetime(at)
        seen = self.observer.at(t).observe(self.moon).apparent()
        return float(seen.fraction_illuminated(self.sun))

    def moon_phase_angle(self, at: datetime) -> float:
        """0 is new, 90 first quarter, 180 full, 270 last quarter."""
        return float(almanac.moon_phase(self.eph, self.ts.from_datetime(at)).degrees)

    def magnitude(self, obj: SkyObject, at: datetime) -> float | None:
        if obj.body is None:
            return obj.magnitude
        if obj.body == 10:
            return SUN_MAGNITUDE
        if obj.type != "planet":
            return None  # no trustworthy formula here for the Moon or Pluto
        seen = self.observer.at(self.ts.from_datetime(at)).observe(self.target(obj))
        value = float(planetary_magnitude(seen))
        return round(value, 2) if np.isfinite(value) else None

    def report(self, obj: SkyObject, at: datetime | None = None) -> Report:
        at = at or clock.now()
        t = self.ts.from_datetime(at)
        here = self.observer.at(t)
        seen = here.observe(self.target(obj)).apparent()
        sun = here.observe(self.sun).apparent()
        moon = here.observe(self.moon).apparent()
        position = self.position(obj, at)
        up = position.altitude > self.horizon(obj)
        rise, sets = self.next_rise(obj, at), self.next_set(obj, at)
        highest = self.next_highest(obj, at)
        pattern = "rises_and_sets" if rise or sets else "always_up" if up else "never_rises"
        sun_altitude = float(sun.altaz()[0].degrees)
        from_sun = float(seen.separation_from(sun).degrees)
        return Report(
            at=at,
            position=position,
            above_horizon=up,
            dark_enough=sun_altitude <= self.settings.dark_sun_altitude,
            sun_altitude=sun_altitude,
            sun_separation=from_sun,
            moon_separation=(
                None if obj.body == 301 else float(seen.separation_from(moon).degrees)
            ),
            moon_illumination=self.illumination(at),
            magnitude=self.magnitude(obj, at),
            next_rise=rise,
            next_highest=highest,
            highest_altitude=self.position(obj, highest).altitude if highest else None,
            next_set=sets,
            pattern=pattern,
            near_sun=from_sun < self.settings.sun_warning_degrees,
        )
