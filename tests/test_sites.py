"""Stage 4: which observatories have a good view."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from engine.api.app import PREFIX, create_app
from engine.astro.sites import judge, load_sites
from engine.service import Engine
from tests.conftest import make_config
from tests.fakes import FakeInternet
from tests.test_space_weather import Clock

NOW = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
SITES = {s.name: s for s in load_sites()}
World = tuple[Engine, FakeInternet, Clock]


@pytest.fixture
def world(tmp_path: Path, ephemeris: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    fake, web = Clock(), FakeInternet()
    fake.time = NOW
    monkeypatch.setattr("engine.clock.now", fake)
    engine = Engine(make_config(None, tmp_path), web.client)
    engine.ephemeris.path = ephemeris
    engine.load_sky()
    yield engine, web, fake
    engine.close()


def test_positions_of_famous_observatories() -> None:
    """Compared with the heights and places the observatories give for themselves."""
    for name, lat, lon, height in [
        ("Paranal Observatory", -24.627, -70.404, 2635),
        ("Mauna Kea Observatories", 19.826, -155.475, 4145),
        ("Siding Spring Observatory", -31.273, 149.064, 1165),
        ("Pic du Midi Observatory", 42.937, 0.143, 2877),
    ]:
        site = SITES[name]
        assert abs(site.lat - lat) < 0.01 and abs(site.lon - lon) < 0.01
        assert abs(site.elevation_m - height) < 60


def test_ranking(world: World) -> None:
    engine, web, _ = world
    data = engine.best_sites("Jupiter")
    assert len(data.sites) == 26
    scores = [s.score for s in data.sites]
    assert scores == sorted(scores, reverse=True) and scores[0] > 0
    for site in data.sites:
        assert site.possible == (site.object_altitude >= 15 and site.dark)
        assert site.possible or site.score == 0
        assert site.cloud_forecast_for == datetime(2026, 12, 21, 22, tzinfo=UTC)
    # At 22:05 UTC it is afternoon in Hawaii and night in the Canary Islands.
    dark = {s.name: s.dark for s in data.sites}
    assert dark["Roque de los Muchachos Observatory"] and not dark["Mauna Kea Observatories"]
    assert data.cloud_credit and "cannot control" in data.note
    engine.best_sites("Saturn")
    assert web.calls["/v1/forecast"] == 1, "the forecast is shared"


def test_altitudes_match_the_main_calculation(world: World, tmp_path: Path) -> None:
    """The same sum as /objects, which was checked against Horizons in stage 1."""
    engine, _, _ = world
    site = SITES["Teide Observatory"]
    config = make_config(None, tmp_path / "there", location={
        "latitude": site.lat, "longitude": site.lon, "elevation_m": site.elevation_m})  # fmt: skip
    there = Engine(config, FakeInternet().client)
    there.ephemeris.path = engine.ephemeris.path
    there.load_sky()
    for name in ("Jupiter", "M42"):
        ranked = next(s for s in engine.best_sites(name).sites if s.name == site.name)
        assert ranked.object_altitude == pytest.approx(there.object(name).altitude, abs=0.1)
    there.close()


def test_judging() -> None:
    site = SITES["Teide Observatory"]

    def score(altitude: float, sun: float, cloud: float | None) -> float:
        return judge(site, "X", altitude, sun, cloud, is_sun=False).score

    assert score(60, -30, 0) > score(30, -30, 0) > score(20, -30, 0) > 0
    assert score(60, -30, 10) > score(60, -30, None) > score(60, -30, 90)
    assert score(60, -30, 0) > score(60, -14, 0) > 0
    assert score(10, -30, 0) == score(60, -5, 0) == score(-10, -30, 0) == 0


def test_without_a_forecast(world: World) -> None:
    engine, web, clock = world
    limit = {"error": True, "reason": "Daily API request limit exceeded."}
    web.replace["open-meteo"] = lambda: httpx.Response(429, json=limit)
    data = engine.best_sites("Jupiter")
    assert data.sites[0].score > 0 and data.sites[0].cloud_percent is None
    assert "no cloud forecast is available" in data.sites[0].reasons
    assert data.cloud_credit is None
    next_check = engine.cloud.health().next_check
    assert next_check and next_check - NOW >= timedelta(hours=1)
    clock.time += timedelta(minutes=30)
    engine.best_sites("Jupiter")
    assert web.calls["/v1/forecast"] == 1


def test_an_old_forecast_is_used_for_its_own_hours_only(world: World) -> None:
    engine, web, clock = world
    engine.best_sites("Jupiter")
    web.replace["open-meteo"] = lambda: httpx.Response(503)
    clock.time += timedelta(hours=20)
    assert engine.best_sites("Jupiter").sites[0].cloud_percent is not None
    clock.time += timedelta(days=2)
    assert engine.best_sites("Jupiter").sites[0].cloud_percent is None


@pytest.mark.parametrize("body", ["[]", "{}", "x", '[{"hourly": {}}]'])
def test_bad_forecasts(world: World, body: str) -> None:
    engine, web, _ = world
    web.replace["open-meteo"] = lambda: httpx.Response(200, text=body)
    assert engine.best_sites("Jupiter").sites[0].cloud_percent is None
    assert engine.cloud.health().status == "error"


def test_the_sun(world: World) -> None:
    data = world[0].best_sites("Sun")
    assert data.sites[0].possible and not data.sites[0].dark
    assert [w.code for w in data.warnings] == ["near_sun"]


def test_api(world: World) -> None:
    client = TestClient(create_app(world[0]), base_url="http://127.0.0.1")
    assert client.get(f"{PREFIX}/sites/best?object=jupiter").json()["data"]["object"] == "Jupiter"
    assert client.get(f"{PREFIX}/sites/best").status_code == 400
    typo = client.get(f"{PREFIX}/sites/best?object=Jupitr")
    assert typo.status_code == 404 and typo.json()["error"]["suggestions"] == ["Jupiter"]
    empty = client.get(f"{PREFIX}/asteroids/approaches")
    assert empty.status_code == 503 and empty.json()["error"]["code"] == "source_unavailable"
    world[0].asteroids.collect()
    body = client.get(f"{PREFIX}/asteroids/approaches?days=3").json()
    assert body["meta"]["stale"] is False and len(body["data"]["approaches"]) == 7
    assert client.get(f"{PREFIX}/asteroids/approaches?days=61").status_code == 400
