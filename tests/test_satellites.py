"""Stage 3's acceptance test, and CelesTrak's usage rules.

The space station is checked against two sources that do not use CelesTrak's orbits: NASA Mission
Control's published trajectory, and JPL Horizons.
"""

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from skyfield.api import wgs84

from engine import clock
from engine.api.app import PREFIX, create_app
from engine.astro.satellites import Satellites, is_stale
from engine.collectors.base import SourceError
from engine.collectors.celestrak import Orbit, read_orbits
from engine.service import Engine
from tests.conftest import FIXTURES, SITES, make_config
from tests.fakes import FakeInternet
from tests.test_space_weather import Clock

NOW = datetime(2026, 12, 21, 22, 20, tzinfo=UTC)
ISS = 25544
KM = 50


def orbits(group: str) -> dict[int, Orbit]:
    text = (FIXTURES / "celestrak" / f"{group}.csv").read_text("utf-8")
    return {o.norad_id: o for o in read_orbits(text)}


STATIONS = orbits("stations")


@pytest.fixture
def engine(tmp_path: Path, ephemeris: Path) -> Iterator[Engine]:
    fake = Clock()
    fake.time = NOW
    with patch.object(clock, "now", fake):
        made = Engine(make_config("greenwich", tmp_path), FakeInternet().client)
        made.ephemeris.path = ephemeris
        made.load_sky()
        yield made
        made.close()


@pytest.fixture(scope="module")
def tracker(ephemeris: Path) -> Satellites:
    from skyfield.api import load, load_file

    return Satellites(load.timescale(builtin=True), load_file(str(ephemeris)))


def nasa_positions() -> list[tuple[datetime, np.ndarray]]:
    out = []
    for line in (FIXTURES / "iss" / "nasa_oem_extract.txt").read_text("utf-8").splitlines():
        parts = line.split()
        if len(parts) == 7 and parts[0].startswith("2026-"):
            when = datetime.fromisoformat(parts[0]).replace(tzinfo=UTC)
            out.append((when, np.array([float(v) for v in parts[1:4]])))
    return out


def test_iss_matches_nasa_mission_control(tracker: Satellites) -> None:
    """Straight-line distance in space between our position and NASA's."""
    checked = nasa_positions()
    assert len(checked) >= 3
    satellite = tracker._satellite(STATIONS[ISS])
    for when, theirs in checked:
        ours = satellite.at(tracker.ts.from_datetime(when)).position.km
        assert np.linalg.norm(ours - theirs) < KM, when


def horizons(name: str) -> list[list[str]]:
    text = (FIXTURES / "iss" / name).read_text("utf-8")
    return [r.split() for r in text.split("$$SOE\n")[1].split("$$EOE")[0].splitlines()]


def test_iss_place_over_the_ground_matches_horizons(tracker: Satellites) -> None:
    """Rebuild direction and distance from our latitude, longitude and height."""
    lat, lon, height = SITES["greenwich"]
    here = wgs84.latlon(lat, lon, elevation_m=height)
    rows = horizons("hz_iss_pos.txt")
    assert len(rows) == 4
    for row in rows:
        when = datetime.strptime(f"{row[0]} {row[1][:8]}", "%Y-%b-%d %H:%M:%S").replace(tzinfo=UTC)
        azimuth, altitude, distance = (float(v) for v in row[-4:-1])
        (place,) = tracker.places(STATIONS[ISS], [when])
        spot = wgs84.latlon(place.lat, place.lon, elevation_m=place.altitude_km * 1000)
        alt, az, away = (spot - here).at(tracker.ts.from_datetime(when)).altaz()
        ours = _vector(alt.degrees, az.degrees, away.km)
        assert np.linalg.norm(ours - _vector(altitude, azimuth, distance)) < KM, when


def _vector(altitude: float, azimuth: float, distance: float) -> Any:
    a, z = math.radians(altitude), math.radians(azimuth)
    flat = math.cos(a)
    return distance * np.array([flat * math.sin(z), flat * math.cos(z), math.sin(a)])


def test_passes_match_horizons(tracker: Satellites) -> None:
    """Every pass above 10 degrees that Horizons lists, before looking at light and darkness."""
    start = datetime(2026, 12, 21, 14, tzinfo=UTC)
    satellite = tracker._satellite(STATIONS[ISS])
    lat, lon, height = SITES["greenwich"]
    here = wgs84.latlon(lat, lon, elevation_m=height)
    t0, t1 = (tracker.ts.from_datetime(start + timedelta(days=d)) for d in (0, 3))
    times, kinds = satellite.find_events(here, t0, t1, altitude_degrees=10)
    ours = [t.utc_datetime() for t, k in zip(times, kinds, strict=True) if k == 0]
    theirs = []
    for row in horizons("hz_iss_rts.txt"):
        if row[2][-1] == "r":
            when = datetime.strptime(" ".join(row[:2]), "%Y-%b-%d %H:%M").replace(tzinfo=UTC)
            theirs.append(when)
    assert len(theirs) >= 10
    for when in theirs:
        assert min(abs(o - when) for o in ours) <= timedelta(minutes=1.5), when


def test_visible_passes_are_really_visible(tracker: Satellites, ephemeris: Path) -> None:
    found = tracker.passes(STATIONS[ISS], SITES["greenwich"], NOW, NOW + timedelta(days=3), 10, -6)
    assert 3 <= len(found) <= 12
    lat, lon, height = SITES["greenwich"]
    here = wgs84.latlon(lat, lon, elevation_m=height)
    satellite = tracker._satellite(STATIONS[ISS])
    for p in found:
        assert p.start.time < p.end.time and p.start.time <= p.highest.time <= p.end.time
        assert p.end.time - p.start.time < timedelta(minutes=8)
        assert p.highest.altitude >= max(p.start.altitude, p.end.altitude) >= 9.9
        for point in (p.start, p.highest, p.end):
            t = tracker.ts.from_datetime(point.time)
            sun = tracker.eph["sun"].at(t).position.km - tracker.eph["earth"].at(t).position.km
            sun_way = sun / np.linalg.norm(sun)
            up = here.at(t).position.km / np.linalg.norm(here.at(t).position.km)
            assert math.degrees(math.asin(float(up @ sun_way))) < -5.5
            # A simple check of our own: outside the cylinder behind the Earth.
            ours = satellite.at(t).position.km
            along = float(ours @ sun_way)
            assert along > 0 or np.linalg.norm(ours - along * sun_way) > 6330


def test_six_and_nine_digit_numbers(tracker: Satellites) -> None:
    assert STATIONS[100057].name == "SOYUZ-MS 29"
    text = (FIXTURES / "celestrak" / "stations.csv").read_text("utf-8")
    big = read_orbits(text.replace(",25544,", ",799500123,"))[0]
    assert big.norad_id == 799500123
    (ours,) = tracker.places(big, [NOW])
    (iss,) = tracker.places(STATIONS[ISS], [NOW])
    assert (ours.lat, ours.lon) == (iss.lat, iss.lon)


def test_old_orbits_are_marked() -> None:
    iss, high = STATIONS[ISS], orbits("weather")[28912]
    assert not is_stale(iss, iss.epoch + timedelta(days=2))
    assert is_stale(iss, iss.epoch + timedelta(days=4))
    assert not is_stale(high, high.epoch + timedelta(days=4))
    assert is_stale(high, high.epoch + timedelta(days=15))


def test_high_orbits_have_no_passes(tracker: Satellites) -> None:
    high = orbits("weather")[28912]
    assert tracker.passes(high, SITES["greenwich"], NOW, NOW + timedelta(days=3), 10, -6) == []


# ---------------------------------------------------------------- CelesTrak's rules


def make(folder: Path, web: FakeInternet) -> Engine:
    return Engine(make_config("greenwich", folder), web.client)


def test_never_more_than_every_two_hours(tmp_path: Path) -> None:
    fake, web = Clock(), FakeInternet()
    with patch.object(clock, "now", fake):
        engine = make(tmp_path, web)
        for _ in range(3):
            engine.celestrak.collect()
            fake.time += timedelta(minutes=30)
        assert web.calls["stations"] == 1
        engine.close()
        engine = make(tmp_path, web)  # restarting must not get round the limit
        engine.celestrak.collect()
        assert web.calls["stations"] == 1
        fake.time += timedelta(hours=1)
        engine.celestrak.collect()
        assert web.calls["stations"] == 2
        engine.close()


@pytest.mark.parametrize("status", [301, 403, 404, 429, 502])
def test_other_replies_stop_until_a_person_looks(tmp_path: Path, status: int) -> None:
    fake, web = Clock(), FakeInternet()
    with patch.object(clock, "now", fake):
        engine = make(tmp_path, web)
        web.replace["GROUP=visual"] = lambda: httpx.Response(status)
        with pytest.raises(SourceError):
            engine.celestrak.collect()
        assert engine.celestrak.health().status == "blocked"
        calls = web.calls["/NORAD/elements/gp.php"]
        assert calls == 2, "must not go on to the next group"
        assert engine.celestrak.group("stations"), "what did arrive is kept"
        fake.time += timedelta(days=2)
        with pytest.raises(SourceError):
            engine.celestrak.collect()
        assert web.calls["/NORAD/elements/gp.php"] == calls
        engine.close()


@pytest.mark.parametrize("status", [500, 503])
def test_waits_15_minutes_and_does_not_repeat_what_worked(tmp_path: Path, status: int) -> None:
    fake, web = Clock(), FakeInternet()
    with patch.object(clock, "now", fake):
        engine = make(tmp_path, web)
        web.replace["GROUP=visual"] = lambda: httpx.Response(status)
        with pytest.raises(SourceError):
            engine.celestrak.collect()
        health = engine.celestrak.health()
        assert health.status == "error" and health.next_check
        assert health.next_check - fake.time >= timedelta(minutes=15)
        web.replace.clear()
        fake.time = health.next_check
        engine.celestrak.collect()
        assert web.calls["stations"] == 1 and web.calls["weather"] == 1
        engine.close()


@pytest.mark.parametrize("body", ["", "No GP data found", "<html>", "OBJECT_NAME\nISS\n"])
def test_nonsense_is_refused(body: str) -> None:
    with pytest.raises(SourceError):
        read_orbits(body)


# ---------------------------------------------------------------- the API


def test_api(engine: Engine) -> None:
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")

    def get(path: str, status: int = 200) -> dict[str, dict[str, object]]:
        reply = client.get(PREFIX + path)
        assert reply.status_code == status, reply.text
        body: dict[str, dict[str, object]] = reply.json()
        return body

    assert get("/satellites", 503)["error"]["code"] == "source_unavailable"
    engine.celestrak.collect()
    body = client.get(f"{PREFIX}/satellites").json()
    assert body["meta"]["stale"] is False and len(body["data"]["satellites"]) == 17
    iss = next(s for s in body["data"]["satellites"] if s["norad_id"] == ISS)
    assert 400 < iss["altitude_km"] < 440 and 7.5 < iss["speed_km_s"] < 7.8
    points = client.get(f"{PREFIX}/satellites/{ISS}/track?minutes=10").json()["data"]["points"]
    assert len(points) == 21
    assert (points[0]["lat"], points[0]["lon"]) == (iss["lat"], iss["lon"])
    assert client.get(f"{PREFIX}/satellites/{ISS}/passes").json()["data"]["passes"]
    assert client.get(f"{PREFIX}/satellites/{ISS}/passes").json()["data"]["note"] is None
    high = client.get(f"{PREFIX}/satellites/28912/passes").json()["data"]
    assert high["passes"] == [] and high["note"] == "orbit_too_high"
    assert get("/satellites?group=starlink", 404)["error"]["suggestions"]
    assert get("/satellites/1/track", 404)["error"]["code"] == "satellite_not_found"
    get(f"/satellites/{ISS}/track?minutes=0", 400)
    get(f"/satellites/{ISS}/passes?days=11", 400)
    for group in ("visual", "weather"):
        assert len(client.get(f"{PREFIX}/satellites?group={group}").json()["data"]["satellites"])


def test_only_passes_need_a_location(tmp_path: Path, ephemeris: Path) -> None:
    engine = Engine(make_config(None, tmp_path), FakeInternet().client)
    engine.ephemeris.path = ephemeris
    engine.load_sky()
    engine.celestrak.collect()
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")
    assert client.get(f"{PREFIX}/satellites").status_code == 200
    reply = client.get(f"{PREFIX}/satellites/{ISS}/passes")
    assert reply.status_code == 503 and reply.json()["error"]["code"] == "location_not_set"
    engine.close()
