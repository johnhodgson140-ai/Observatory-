"""Turns JPL's fireballs and asteroid close approaches into events."""

import logging
import math
from datetime import datetime, timedelta

from engine import clock
from engine.api.models import EarthPlace
from engine.collectors.jpl import CloseApproach, Fireball
from engine.events.log import Draft, EventLog, event_id
from engine.events.scoring import Relevance, scale
from engine.events.space_weather import Observer

log = logging.getLogger(__name__)
CNEOS = "NASA JPL CNEOS"
FIREBALL_URL = "https://cneos.jpl.nasa.gov/fireballs/"
APPROACH_URL = "https://cneos.jpl.nasa.gov/ca/"
EARTH_KM = 6371.0
FIREBALL_STRENGTH = [(-1.0, 0.15), (0.0, 0.4), (1.0, 0.65), (2.0, 0.85), (2.65, 1.0)]
APPROACH_STRENGTH = [(0.05, 0.9), (0.1, 0.8), (0.5, 0.55), (1.0, 0.4), (5.0, 0.15), (20.0, 0.0)]
SIZE_BONUS = [(17.0, 0.4), (22.0, 0.25), (26.0, 0.0)]
# JPL has no ID for a fireball. A changed time this small is taken as a correction.
SAME_FIREBALL = timedelta(minutes=10)
SAME_APPROACH = timedelta(days=15)
# More than this many missing at once looks like a faulty reply, not like withdrawals.
MOST_WITHDRAWN = 3


# ---------------------------------------------------------------- fireballs


def words(lat: float, lon: float) -> str:
    return f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'} {abs(lon):.1f}°{'E' if lon >= 0 else 'W'}"


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(h)))


def seen_from_here(observer: Observer, row: Fireball) -> Relevance | None:
    here = (observer.latitude, observer.longitude)
    if here[0] is None or here[1] is None or row.lat is None or row.lon is None:
        return None
    if row.altitude_km is None:
        return None
    # How far away something at this height is still above the horizon.
    reach = EARTH_KM * math.acos(EARTH_KM / (EARTH_KM + max(row.altitude_km, 0)))
    if distance_km((here[0], here[1]), (row.lat, row.lon)) <= reach:
        return Relevance(1.0, "it was above the horizon at your location")
    return Relevance(0.0, "it was too far away to be seen from your location")


def fireball_draft(row: Fireball, key: str, observer: Observer) -> Draft:
    known = row.lat is not None and row.lon is not None
    where = words(row.lat, row.lon) if row.lat is not None and row.lon is not None else None
    high = f", {row.altitude_km:g} km up" if row.altitude_km is not None else ""
    place = f"at {where}{high}" if where else f"at a place that was not reported{high}"
    return Draft(
        source=CNEOS,
        key=key,
        type="fireball",
        kind="fireball",
        title=f"Fireball at {where}" if where else "Fireball, place not reported",
        summary=(
            f"A very bright meteor was brightest at {row.at:%H:%M} UTC on {row.at.day} "
            f"{row.at:%B %Y}, {place}. Its energy was about {row.energy_kt:g} kilotons of TNT. "
            "US government sensors recorded it, and reports can be published long afterwards."
        ),
        strength=scale(math.log10(max(row.energy_kt, 1e-3)), FIREBALL_STRENGTH),
        strength_reason=f"about {row.energy_kt:g} kilotons",
        started_at=None,
        peak_at=row.at,
        original=row.original,
        source_url=FIREBALL_URL,
        earth=EarthPlace(lat=row.lat, lon=row.lon, place=None)
        if known and row.lat is not None and row.lon is not None
        else None,
        relevance=seen_from_here(observer, row),
        details={
            "energy_kt": row.energy_kt,
            "radiated_joules": row.radiated_joules,
            "altitude_km": row.altitude_km,
            "speed_km_s": row.speed_km_s,
        },
    )


def record_fireballs(events: EventLog, rows: list[Fireball], observer: Observer) -> None:
    """`rows` is the whole list for the last year, oldest first."""
    if not rows:
        return
    # Older ones may only be missing because the list no longer reaches that far.
    since = clock.now() - timedelta(days=360)
    listed = {f"fireball:{clock.iso(r.at)}" for r in rows}
    missing = {
        key: event.peak_at
        for key, event, _ in events.of_type("fireball", since)
        if key not in listed and event.status != "retracted" and event.peak_at
    }
    for row in rows:
        key = f"fireball:{clock.iso(row.at)}"
        if events.by_key(CNEOS, key) is None:
            moved = [k for k, at in missing.items() if abs(at - row.at) <= SAME_FIREBALL]
            if moved:
                key = moved[0]
        missing.pop(key, None)
        events.save(fireball_draft(row, key, observer))
    withdraw(events, list(missing), "JPL has removed this fireball from its list.")


def withdraw(events: EventLog, keys: list[str], why: str) -> None:
    if len(keys) > MOST_WITHDRAWN:
        log.warning("%d events are missing from JPL's list, so none were withdrawn", len(keys))
        return
    for key in keys:
        events.retract(CNEOS, key, why)


# ---------------------------------------------------------------- asteroids


def size_words(row: CloseApproach) -> str:
    small, large = row.diameter_min_m, row.diameter_max_m
    if small is None or large is None:
        return ""
    if row.size_source == "measured":
        return f", about {(small + large) / 2:,.0f} m across,"
    return f", probably between {small:,.0f} and {large:,.0f} m across,"


def safety_words(row: CloseApproach) -> str:
    if row.distance_min_km > 10_000 + EARTH_KM:
        return (
            f"A close approach is not an impact risk: even the nearest path that fits the "
            f"measurements is {row.distance_min_km:,.0f} km away."
        )
    return "Its path is still uncertain. Follow the link for what NASA says about it."


def approach_draft(row: CloseApproach, key: str) -> Draft:
    moons = f"{row.distance_lunar:.2g} times the Moon's distance"
    brightness = row.absolute_magnitude
    bonus = scale(brightness, SIZE_BONUS) if brightness is not None else 0.0
    at = row.closest_at
    return Draft(
        source=CNEOS,
        key=key,
        type="asteroid_approach",
        kind="asteroid approach",
        title=f"Asteroid {row.label} passes Earth",
        summary=(
            f"Asteroid {row.label}{size_words(row)} is closest at {at:%H:%M} UTC on {at.day} "
            f"{at:%B %Y}, {row.distance_km:,.0f} km away ({moons}). {safety_words(row)}"
        ),
        strength=min(scale(row.distance_lunar, APPROACH_STRENGTH) + bonus, 1.0),
        strength_reason=f"passes at {moons}",
        started_at=None,
        peak_at=at,
        original=row.original,
        source_url=APPROACH_URL,
        details={
            "designation": row.designation,
            "distance_km": round(row.distance_km),
            "distance_lunar": round(row.distance_lunar, 3),
            "speed_km_s": round(row.speed_km_s, 2),
            "diameter_min_m": row.diameter_min_m,
            "diameter_max_m": row.diameter_max_m,
            "size_source": row.size_source,
        },
    )


def known_approaches(events: EventLog) -> dict[str, datetime]:
    return {
        key: event.peak_at
        for key, event, _ in events.of_type("asteroid_approach", clock.now() - timedelta(days=30))
        if event.peak_at
    }


def approach_key(row: CloseApproach, known: dict[str, datetime]) -> str | None:
    """The event for this approach, even if its time or the asteroid's number has changed."""
    for key, at in known.items():
        if key.split("@")[0] == row.identity and abs(at - row.closest_at) <= SAME_APPROACH:
            return key
    return None


def approach_event(events: EventLog, key: str | None) -> str | None:
    return event_id(CNEOS, key) if key and events.by_key(CNEOS, key) else None


def record_approaches(events: EventLog, rows: list[CloseApproach], closest: float) -> None:
    """`closest` is how near one must come, in lunar distances, to become an event."""
    if not rows:
        return
    known = known_approaches(events)
    seen = set()
    for row in rows:
        key = approach_key(row, known)
        if key is None and row.distance_lunar <= closest:
            key = f"{row.identity}@{row.closest_at:%Y-%m-%d}"
        if key:
            seen.add(key)
            events.save(approach_draft(row, key))
    gone = []
    for key, at in known.items():
        event = events.by_key(CNEOS, key)
        listed = rows[0].closest_at <= at <= rows[-1].closest_at
        current = event is not None and event.status != "retracted"
        if current and key not in seen and listed and at > clock.now():
            gone.append(key)
    withdraw(events, gone, "JPL no longer lists this as a close approach.")
