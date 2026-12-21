"""Stage 4: fireballs and asteroids. The famous fireballs are ones whose places everybody knows."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from engine.collectors.base import USER_AGENT, SourceError
from engine.collectors.jpl import read_approach, read_fireball, read_table, read_uncertainty
from engine.events.log import event_id
from engine.events.solar_system import CNEOS, record_approaches, record_fireballs, seen_from_here
from engine.events.space_weather import Observer
from engine.service import Engine
from tests.conftest import FIXTURES, fixture_json, make_config
from tests.fakes import FakeInternet
from tests.test_space_weather import Clock

NOW = datetime(2026, 12, 21, 22, 30, tzinfo=UTC)
NOWHERE = Observer(None, None, lambda _: None)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fake, web = Clock(), FakeInternet()
    fake.time = NOW
    monkeypatch.setattr("engine.clock.now", fake)
    engine = Engine(make_config("greenwich", tmp_path), web.client)
    yield engine, web, fake
    engine.close()


def famous() -> dict[str, Any]:
    body = (FIXTURES / "jpl" / "fireball_famous.json").read_bytes()
    return {r["date"][:10]: read_fireball(r) for r in read_table(body, "1.2")}


@pytest.mark.parametrize(
    ("date", "box"),
    [  # south, north, west, east edges of a box round the place each one is known for
        ("2013-02-15", (54, 56, 60, 62)),  # Chelyabinsk, Russia
        ("2008-10-07", (20, 22, 31, 34)),  # 2008 TC3, Sudan
        ("2009-10-08", (-5, -3, 119, 122)),  # Bone, Indonesia: south of the equator
        ("2018-12-18", (56, 58, 171, 174)),  # Bering Sea
        ("2019-06-22", (14, 16, -68, -65)),  # 2019 MO, near Puerto Rico: western side
    ],
)
def test_fireballs_are_on_the_correct_side_of_the_world(
    date: str, box: tuple[int, int, int, int]
) -> None:
    row = famous()[date]
    assert box[0] < row.lat < box[1] and box[2] < row.lon < box[3]


def test_south_and_west_together() -> None:
    rows = read_table((FIXTURES / "jpl" / "fireball.json").read_bytes(), "1.2")
    row = read_fireball(rows[0])
    assert (row.lat, row.lon) == (-41.8, -173.1) and row.speed_km_s == 15.2


def test_fireball_without_a_place_or_direction() -> None:
    assert famous()["2024-08-20"].lat is None
    row = read_table((FIXTURES / "jpl" / "fireball.json").read_bytes(), "1.2")[0]
    unknown = read_fireball({**row, "lon-dir": None})
    assert unknown.lat is None and unknown.lon is None
    with pytest.raises(ValueError):
        read_fireball({**row, "lat": "-41.8"})


def test_fireball_events(world: Any) -> None:
    engine, web, clock = world
    engine.fireballs.collect()
    events = engine.events.page(types=["fireball"], limit=200)[0]
    assert len(events) > 80 and all(e.status == "confirmed" for e in events)
    newest = events[0]
    assert (newest.earth.lat, newest.earth.lon) == (-41.8, -173.1)
    assert newest.peak_at == datetime(2026, 10, 4, 3, 14, 45, tzinfo=UTC)
    assert "4 October 2026" in newest.summary and newest.detected_at == NOW
    assert [e for e in events if e.earth is None], "one has no place, and says so"
    seq = engine.events.newest_seq()
    clock.time += timedelta(days=1)
    engine.fireballs.collect()
    assert engine.events.newest_seq() == seq, "the same list again changes nothing"


def test_fireball_corrected_and_removed(world: Any) -> None:
    engine, _, _ = world
    rows = [r for r in famous_recent()]
    record_fireballs(engine.events, rows, NOWHERE)
    before = engine.events.page(types=["fireball"])[0]
    moved = rows[-1].model_copy(update={"at": rows[-1].at + timedelta(seconds=40)})
    record_fireballs(engine.events, [*rows[1:-1], moved], NOWHERE)
    after = {e.id: e for e in engine.events.page(types=["fireball"])[0]}
    assert set(after) == {e.id for e in before}, "a corrected time is the same event"
    assert after[before[0].id].peak_at == moved.at
    assert [e.status for e in after.values()].count("retracted") == 1
    record_fireballs(engine.events, rows[-1:], NOWHERE)
    left = engine.events.page(types=["fireball"])[0]
    assert [e.status for e in left].count("retracted") == 1, "a broken list withdraws nothing"


def famous_recent() -> list[Any]:
    rows = read_table((FIXTURES / "jpl" / "fireball.json").read_bytes(), "1.2")[:8]
    return sorted(map(read_fireball, rows), key=lambda r: r.at)


def test_could_it_be_seen_from_here() -> None:
    row = famous()["2013-02-15"]
    near = seen_from_here(Observer(55.2, 61.4, lambda _: None), row)
    far = seen_from_here(Observer(51.5, 0.0, lambda _: None), row)
    assert near and near.value == 1 and far and far.value == 0
    assert seen_from_here(NOWHERE, row) is None


# ---------------------------------------------------------------- asteroids


def approaches(engine: Engine) -> list[Any]:
    kept = engine.asteroids.kept()
    assert kept
    return kept[1]


def test_approach_numbers(world: Any) -> None:
    engine, _, _ = world
    engine.asteroids.collect()
    row = next(r for r in approaches(engine) if r.designation == "2026 YE2")
    # JPL says 10:09 TDB, and TDB is 69.184 seconds ahead of UTC.
    exact = datetime(2026, 12, 20, tzinfo=UTC) + timedelta(days=0.422962342, seconds=-69.184)
    assert abs(row.closest_at - exact) < timedelta(seconds=0.1)
    assert row.distance_km == pytest.approx(305_865, abs=5)
    assert row.distance_lunar == pytest.approx(0.796, abs=0.001)
    assert row.size_source == "estimated" and row.diameter_min_m == 13 and row.diameter_max_m == 30
    assert row.name is None and row.label == "2026 YE2"


def test_approach_events_are_few_and_calm(world: Any) -> None:
    engine, web, _ = world
    engine.asteroids.collect()
    events = engine.events.page(types=["asteroid_approach"])[0]
    assert [e.title for e in events] == ["Asteroid 2026 YE2 passes Earth"]
    assert "not an impact risk" in events[0].summary
    data = engine.approaches(60)
    assert len(data.approaches) == 35 and data.approaches[0].designation == "2026 XB3"
    assert data.approaches[0].event_id is None


def test_approach_revised_renumbered_and_dropped(world: Any) -> None:
    engine, _, _ = world
    engine.asteroids.collect()
    rows = approaches(engine)
    # Pretend 2016 VO1, now number 893859, comes much closer.
    one = next(r for r in rows if r.designation == "893859")
    assert one.identity == "2016 VO1" and one.label == "893859 (2016 VO1)"
    raw = {**one.original, "dist": "0.001", "des": "2016 VO1", "fullname": " (2016 VO1)"}
    ts = engine.asteroids.ts
    others = [r for r in rows if r is not one]
    late = read_approach({**others[-1].original, "jd": "2461452.0"}, ts)
    record_approaches(engine.events, [*others, read_approach(raw, ts), late], 1)
    ident = event_id(CNEOS, "2016 VO1@2027-02-14")
    assert engine.events.get(ident).title == "Asteroid 2016 VO1 passes Earth"
    record_approaches(engine.events, [*others, one, late], 1)
    event = engine.events.get(ident)
    assert event.title == "Asteroid 893859 (2016 VO1) passes Earth", "still the same event"
    record_approaches(engine.events, [*others, late], 1)
    assert engine.events.get(ident).status == "retracted"


def test_names_sizes_and_uncertain_paths(world: Any) -> None:
    engine, _, _ = world
    base = fixture_json("jpl/cad.json")
    row = dict(zip(base["fields"], base["data"][0], strict=True))
    ts = engine.asteroids.ts
    apophis = read_approach({**row, "des": "99942", "fullname": " 99942 Apophis (2004 MN4)",
                             "diameter": "0.34", "diameter_sigma": "0.04"}, ts)  # fmt: skip
    assert apophis.name == "Apophis" and apophis.identity == "2004 MN4"
    assert (apophis.diameter_min_m, apophis.diameter_max_m) == pytest.approx((300, 380))
    assert apophis.size_source == "measured"
    unsure = read_approach({**row, "dist": "0.002", "dist_min": "0.00001"}, ts)
    record_approaches(engine.events, [unsure], 1)
    summary = engine.events.page()[0][0].summary
    assert "not an impact risk" not in summary and "uncertain" in summary
    assert [read_uncertainty(t) for t in ("< 00:01", "5_15:51", "?")] == [1, 8151, None]


# ---------------------------------------------------------------- JPL's rules


def test_jpl_is_asked_politely(world: Any) -> None:
    engine, web, _ = world
    seen = []

    def note(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(web(request).status_code, content=web(request).content)

    client = httpx.Client(transport=httpx.MockTransport(note))
    engine.fireballs.client = client
    engine.fireballs.collect()
    assert seen[0].headers["User-Agent"] == USER_AGENT
    assert seen[0].url.params["date-min"] == "2025-12-21"
    config = make_config("greenwich", engine.config.storage.data_dir,
                         sources={"contact": "me@example.org"})  # fmt: skip
    polite = type(engine.asteroids)(engine.db, client, config, lambda _: None)
    polite.collect()
    assert seen[1].headers["User-Agent"].endswith("me@example.org")
    assert "51.4" not in str(seen[0].url) + str(seen[1].url)


@pytest.mark.parametrize(
    "change",
    [
        {"signature": {"version": "2.0"}},
        {"count": "4"},
        {"data": "x"},
        {"fields": ["date"]},
    ],
)
def test_bad_jpl_replies_change_nothing(world: Any, change: dict[str, Any]) -> None:
    engine, web, _ = world
    body = json.dumps({**fixture_json("jpl/fireball.json"), **change})
    web.replace["fireball.api"] = lambda: httpx.Response(200, text=body)
    with pytest.raises(SourceError):
        engine.fireballs.collect()
    assert engine.events.page()[0] == []


def test_empty_list(world: Any) -> None:
    engine, web, _ = world
    reply = {"signature": {"version": "1.5"}, "count": 0}
    web.replace["cad.api"] = lambda: httpx.Response(200, json=reply)
    engine.asteroids.collect()
    assert engine.approaches(7).approaches == []
