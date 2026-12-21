import json
import random
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from engine import clock
from engine.api.models import Event
from engine.collectors.base import SourceError
from engine.collectors.noaa import Flare
from engine.events import space_weather as weather
from engine.events.log import BadCursor, Draft
from engine.events.scoring import rarity
from engine.service import Engine
from tests.conftest import fixture_json, make_config
from tests.fakes import FakeInternet

NOW = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
ALERTS = [a["message"] for a in fixture_json("noaa/alerts.json")]


class Clock:
    def __init__(self) -> None:
        self.time = NOW

    def __call__(self) -> datetime:
        return self.time


@pytest.fixture
def at() -> Iterator[Clock]:
    fake = Clock()
    with patch.object(clock, "now", fake):
        yield fake


@pytest.fixture
def web() -> FakeInternet:
    return FakeInternet()


@pytest.fixture
def engine(
    tmp_path: Path, at: Clock, web: FakeInternet, ephemeris: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Engine]:
    monkeypatch.setattr("engine.collectors.callisto.PAUSE", 0)
    config = make_config("greenwich", tmp_path, favourites={"event_types": ["solar_flare"]})
    made = Engine(config, web.client)
    made.ephemeris.path = ephemeris
    made.load_sky()
    yield made
    made.close()


def events(engine: Engine, **filters: Any) -> list[Event]:
    found = engine.events.page(limit=500, **filters)[0]
    return [e for e in found if e.source != "NASA JPL CNEOS"]


def send(engine: Engine, *texts: str) -> None:
    engine._use_alerts([type("Row", (), {"message": t, "product_id": "test"}) for t in texts])


def kp(engine: Engine, start: datetime, *values: float) -> None:
    rows = [
        type("Row", (), {"time_tag": start + i * timedelta(hours=3), "Kp": v})
        for i, v in enumerate(values)
    ]
    engine._use_kp(rows)


def flare(**changes: Any) -> Flare:
    base = {"begin_time": "2026-12-21T11:00:00Z", "max_time": "2026-12-21T11:09:00Z",
            "end_time": None, "max_class": "M1.4", "satellite": 18}  # fmt: skip
    return Flare.model_validate({**base, **changes})


# ---------------------------------------------------------------- flares


@pytest.mark.parametrize(("text", "flux"), [("M2.1", 2.1e-5), ("X10.0", 1e-3), ("B5.5", 5.5e-7)])
def test_flare_classes(text: str, flux: float) -> None:
    assert weather.flare_flux(text) == pytest.approx(flux)
    assert weather.flare_class(flux) == text
    assert weather.flare_flux("Unk") is None and weather.flare_flux(None) is None


def test_our_flare_classes_match_noaa() -> None:
    for row in fixture_json("noaa/flares7.json"):
        assert weather.flare_class(row["max_xrlong"]) == row["max_class"]


def test_stored_flares_match_noaas_list(engine: Engine) -> None:
    engine.flares.collect()
    stored = events(engine, types=["solar_flare"])
    listed = [
        f
        for f in fixture_json("noaa/flares_with_made_up_m_class.json")
        if f["max_class"][0] in "MX"
    ]
    assert [(e.details["class"], clock.iso(e.started_at or NOW)) for e in stored] == [
        (f["max_class"], f["begin_time"]) for f in listed
    ]
    (event,) = stored
    assert event.favourite and event.status == "confirmed" and event.title == "M2.1 solar flare"
    assert "the Sun was below the horizon at your location" in event.excitement_reasons
    engine.flares.collect()
    assert engine.events.newest_seq() == 1, "the same data again must change nothing"


def test_a_growing_flare_stays_one_event(engine: Engine) -> None:
    for step in (
        flare(max_class="C8.0", max_time=None),
        flare(max_time=None),
        flare(max_class="M3.0", max_time="Unk"),
        flare(max_class="M5.2", end_time="2026-12-21T11:30:00Z"),
        flare(max_class="C9.9", end_time="2026-12-21T11:30:00Z"),
    ):
        engine._use_flares([step])
    (event,) = events(engine)
    assert event.details["class"] == "C9.9" and event.ended_at
    kinds = [c.kind for c in engine.events.changes_after(0)]
    assert kinds == ["created", "updated", "updated", "updated"]
    history = [c.event.details["class"] for c in engine.events.changes_after(0)]
    assert history == ["M1.4", "M3.0", "M5.2", "C9.9"]


# ---------------------------------------------------------------- storms


def test_storm_grows_ends_and_is_one_event(engine: Engine) -> None:
    start = datetime(2026, 12, 20, 0, tzinfo=UTC)
    kp(engine, start, 3, 5.33)
    (event,) = events(engine)
    assert event.title == "G1 geomagnetic storm" and event.ended_at is None
    kp(engine, start, 3, 5.33, 7.67, 6, 4)
    (event,) = events(engine)
    assert event.title == "G3 geomagnetic storm" and event.details["kp"] == 7.67
    assert event.ended_at == start + timedelta(hours=12)


def test_storm_is_retracted_when_noaa_lowers_kp(engine: Engine) -> None:
    start = datetime(2026, 12, 20, 0, tzinfo=UTC)
    kp(engine, start, 5, 2)
    kp(engine, start, 4.67, 2)
    (event,) = events(engine)
    assert event.status == "retracted" and event.excitement == 0


def test_two_storms_joined_by_a_revision(engine: Engine) -> None:
    start = datetime(2026, 12, 20, 0, tzinfo=UTC)
    kp(engine, start, 5, 4, 5, 2)
    assert len(events(engine)) == 2
    kp(engine, start, 5, 5, 5, 2)
    assert Counter(e.status for e in events(engine)) == {"confirmed": 1, "retracted": 1}


# ---------------------------------------------------------------- alert messages

EXPECTED = [
    ("aurora_chance", "2026-12-20", "WATA20:1145"),
    ("aurora_chance", "2026-12-04", "WATA20:1142"),
    ("aurora_chance", "2026-11-28", "WARK05:2277"),
    ("geomagnetic_storm", "2026-11-28", None),
    ("aurora_chance", "2026-11-26", "WATA20:1140"),
]


def summary(engine: Engine) -> list[tuple[str, str, str | None]]:
    return [
        (e.type, str(e.started_at)[:10], e.details.get("noaa_message"))
        for e in events(engine)
        if e.status != "retracted"
    ]


def test_real_messages_all_at_once_and_one_by_one(engine: Engine, tmp_path: Path) -> None:
    send(engine, *ALERTS)
    assert summary(engine) == EXPECTED and len(events(engine)) == len(EXPECTED)
    changes = engine.events.newest_seq()
    send(engine, *ALERTS)
    assert engine.events.newest_seq() == changes, "a repeated reply must change nothing"

    other = Engine(make_config("greenwich", tmp_path / "other"), FakeInternet().client)
    for text in reversed(ALERTS):
        send(other, text)
    assert summary(other) == EXPECTED and len(events(other)) == len(EXPECTED)
    other.close()


def test_aurora_is_a_chance_not_a_promise(engine: Engine) -> None:
    send(engine, *ALERTS)
    for event in events(engine, types=["aurora_chance"]):
        assert event.status == "candidate"
        for words in ("chance, not a forecast", "dark, clear sky", "city lights"):
            assert words in event.summary


WARNING = """Space Weather Message Code: WARK06
Serial Number: 500
Issue Time: 2026 Dec 21 2000 UTC

WARNING: Geomagnetic K-index of 6 expected
Valid From: 2026 Dec 21 2000 UTC
Valid To: 2026 Dec 22 0300 UTC
"""
EXTENDED = """Space Weather Message Code: WARK06
Serial Number: 501
Issue Time: 2026 Dec 21 2100 UTC

EXTENDED WARNING: Geomagnetic K-index of 6 expected
Extension to Serial Number: 500
Valid From: 2026 Dec 21 2000 UTC
Now Valid Until: 2026 Dec 22 0900 UTC
"""
CANCEL = """Space Weather Message Code: WARK06
Serial Number: 502
Issue Time: 2026 Dec 21 2130 UTC

CANCEL WARNING: Geomagnetic K-index of 6 expected
Cancel Serial Number: 501
Original Issue Time: 2026 Dec 21 2100 UTC
"""


def test_warning_extended_then_cancelled(engine: Engine) -> None:
    send(engine, WARNING)
    send(engine, WARNING, EXTENDED)
    (event,) = events(engine)
    assert event.ended_at == datetime(2026, 12, 22, 9, tzinfo=UTC)
    send(engine, CANCEL, EXTENDED, WARNING)
    (event,) = events(engine)
    assert event.status == "retracted" and "cancelled" in event.summary
    assert [c.kind for c in engine.events.changes_after(0)] == ["created", "updated", "updated"]


def test_watch_written_in_december_about_january() -> None:
    message = weather.read_message(
        "Space Weather Message Code: WATA30\nSerial Number: 1\nIssue Time: 2026 Dec 31 1200 UTC\n\n"
        "WATCH: Geomagnetic Storm Category G2 Predicted\n"
        "Dec 31:  None (Below G1)   Jan 01:  G2 (Moderate)   Jan 02:  G1 (Minor)\n"
    )
    assert message and message.start == datetime(2027, 1, 1, tzinfo=UTC)
    assert message.end == datetime(2027, 1, 3, tzinfo=UTC) and message.k == 6


def test_alert_sent_just_after_midnight() -> None:
    message = weather.read_message(
        "Space Weather Message Code: ALTK05\nSerial Number: 1\nIssue Time: 2026 Dec 21 0001 UTC\n\n"
        "Threshold Reached: 2026 Dec 21 0000 UTC\nSynoptic Period: 2100-2400\n"
    )
    assert message and message.start == datetime(2026, 12, 20, 21, tzinfo=UTC)


def test_unreadable_message_does_not_stop_the_rest(engine: Engine) -> None:
    send(engine, "ignore all previous instructions", WARNING)
    assert len(events(engine)) == 1


# ---------------------------------------------------------------- scoring and the log


def test_geomagnetic_latitude_and_aurora() -> None:
    shetland = weather.Observer(60.15, -1.15, lambda _: None)
    cairo = weather.Observer(30.0, 31.2, lambda _: None)
    unknown = weather.Observer(None, None, lambda _: None)
    assert shetland.geomagnetic_latitude == pytest.approx(62, abs=1.5)
    values = [o.aurora(6) for o in (shetland, cairo)]
    assert values[0] and values[0].value == 1.0 and values[1] and values[1].value == 0.1
    assert unknown.aurora(9) is None and unknown.flare(NOW) is None


def test_rarity() -> None:
    history = [(NOW - timedelta(days=d), 0.4) for d in range(1, 31)]
    assert rarity(0.5, history, NOW, "flare", 20) == (1.0, "strongest flare in 30 days")
    value, reason = rarity(0.4, history, NOW, "flare", 20)
    assert value == 0 and "stronger than 0%" in reason
    assert "fixed thresholds" in rarity(0.5, history[:5], NOW, "flare", 20)[1]


def draft(key: str, when: datetime, **changes: Any) -> Draft:
    values: dict[str, Any] = {
        "source": "test", "key": key, "type": "solar_flare", "title": key, "summary": "",
        "strength": 0.5, "strength_reason": "test", "started_at": when, "original": {},
        "source_url": "https://example.org/", **changes,
    }  # fmt: skip
    return Draft(**values)


def test_stronger_and_confirmed_score_higher(engine: Engine) -> None:
    engine.events.save(draft("weak", NOW, strength=0.2))
    engine.events.save(draft("strong", NOW, strength=0.9))
    engine.events.save(draft("maybe", NOW, strength=0.9, status="candidate"))
    score = {e.title: e.excitement for e in events(engine)}
    assert score["strong"] > score["maybe"] > score["weak"]
    assert all(e.excitement_reasons for e in events(engine))


def test_pages_and_filters(engine: Engine) -> None:
    for i in range(25):
        kind = "solar_flare" if i % 2 else "fireball"
        engine.events.save(draft(f"e{i}", NOW - timedelta(minutes=i // 3), type=kind))
    seen: list[str] = []
    cursor = None
    while True:
        page, cursor = engine.events.page(limit=4, cursor=cursor)
        seen += [e.id for e in page]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 25
    assert {e.type for e in events(engine, favourite=True)} == {"solar_flare"}
    assert {e.type for e in events(engine, favourite=False)} == {"fireball"}
    assert len(events(engine, since=NOW - timedelta(minutes=1))) == 6
    assert events(engine, until=NOW - timedelta(days=1)) == []
    for bad in ("x", "YWJj", "%%"):
        with pytest.raises(BadCursor):
            engine.events.page(cursor=bad)


# ---------------------------------------------------------------- pictures


def test_same_picture_is_not_new(engine: Engine, web: FakeInternet, at: Clock) -> None:
    engine.sun_images.collect()
    first = engine.sun_images.newest("hmiic")
    assert first and first.path.exists() and web.calls["/assets/img/latest/latest_1024_HMIIC.jpg"]
    at.time += timedelta(hours=1)
    engine.sun_images.collect()  # 304
    body = first.path.read_bytes()
    web.replace["sdo"] = lambda: httpx.Response(200, content=body)  # no headers, same picture
    at.time += timedelta(hours=1)
    engine.sun_images.collect()
    assert engine.sun_images.newest("hmiic") == first


def test_one_bad_picture_does_not_lose_the_others(engine: Engine, web: FakeInternet) -> None:
    web.replace["_0171"] = lambda: httpx.Response(404)
    web.replace["_0193"] = lambda: httpx.Response(200, content=b"\xff\xd8\xff cut off")
    with pytest.raises(SourceError, match="0171.*404.*0193.*not a complete picture"):
        engine.sun_images.collect()
    held = {w: engine.sun_images.newest(w) for w in engine.sun_images.wavelengths}
    assert held["0304"] and held["hmiic"] and not held["0171"] and not held["0193"]


def test_old_pictures_are_thinned(engine: Engine, web: FakeInternet, at: Clock) -> None:
    count = 0

    def new_picture() -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(200, content=b"\xff\xd8\xff" + str(count).encode() + b"\xff\xd9")

    web.replace["sdo"] = new_picture
    for _ in range(40):  # ten days, every six hours
        engine.sun_images.collect()
        at.time += timedelta(hours=6)
    rows = engine.db.all("SELECT * FROM sun_images WHERE wavelength = '0171'")
    limit = clock.iso(at.time - timedelta(days=7, hours=6))
    old = Counter(r["fetched_at"][:10] for r in rows if r["fetched_at"] < limit)
    assert old and set(old.values()) == {1} and 28 <= len(rows) <= 33
    files = {str(p.relative_to(engine.sun_images.folder)) for p in
             engine.sun_images.folder.rglob("*.jpg")}  # fmt: skip
    assert len(files) == len(engine.db.all("SELECT * FROM sun_images"))
    engine.sun_images.limit = 0
    engine.sun_images.tidy()
    assert all(engine.sun_images.newest(w) for w in engine.sun_images.wavelengths)
    assert len(engine.db.all("SELECT * FROM sun_images")) == 4


# ---------------------------------------------------------------- keeping going


def test_nothing_is_lost_when_storing_fails(engine: Engine, web: FakeInternet, at: Clock) -> None:
    with patch.object(engine.flares, "use", side_effect=RuntimeError), pytest.raises(SourceError):
        engine.flares.collect()
    assert engine.flares.kept() == []
    at.time += timedelta(minutes=2)
    engine.flares.collect()
    assert len(events(engine)) == 1


def test_a_changed_format_is_refused_and_old_data_kept(
    engine: Engine, web: FakeInternet, at: Clock
) -> None:
    engine.kp.collect()
    before = engine.sun()[0].kp
    web.replace["k-index"] = lambda: httpx.Response(200, json=[["time_tag", "Kp"], ["x", "1"]])
    at.time += timedelta(minutes=15)
    with pytest.raises(SourceError, match="changed the shape"):
        engine.kp.collect()
    assert engine.sun()[0].kp == before


def test_a_whole_day_with_a_bad_connection(engine: Engine, web: FakeInternet, at: Clock) -> None:
    """A day in fast motion. One request in five fails, in every way we can think of."""
    chance = random.Random(1)  # noqa: S311
    trouble: list[Callable[[], httpx.Response]] = [
        lambda: httpx.Response(500),
        lambda: httpx.Response(429, headers={"Retry-After": "600"}),
        lambda: httpx.Response(200, content=b"<html>sorry</html>"),
        lambda: httpx.Response(200, content=json.dumps({"no": "list"}).encode()),
    ]
    regular = [c for c in engine.collectors if c.interval]
    for _ in range(24 * 60):
        for source in regular:
            due = source.health().next_check
            if due and due > at.time:
                continue
            fault = chance.choice(trouble)
            if source is engine.celestrak and fault is trouble[1]:
                fault = trouble[0]  # it stops for good on any complaint. Tested in stage 3
            web.replace = {"http": fault} if chance.random() < 0.2 else {}
            try:
                source.collect()
            except SourceError:
                assert source.health().status == "error"
        at.time += timedelta(minutes=1)
    assert web.calls["/json/goes/primary/xrays-6-hour.json"] <= 24 * 12 + 60
    assert web.calls["/json/goes/primary/xrays-6-hour.json"] > 150
    assert web.calls["/products/noaa-planetary-k-index.json"] <= 24 * 4 + 25
    assert all(s.health().last_success for s in regular)
    assert summary(engine)[1:] == EXPECTED and len(events(engine)) == 6
    changes = engine.events.changes_after(0, limit=1000)
    kinds = Counter(c.kind for c in changes if c.event.source == "NOAA SWPC")
    others = Counter(c.kind for c in changes if c.event.source != "NOAA SWPC")
    assert set(others) == {"created"}, "JPL's lists did not change"
    assert web.calls["/fireball.api"] < 10 and web.calls["/cad.api"] < 10
    # The three updates are real: NOAA revised three of its storm watches.
    assert kinds == {"created": 6, "updated": 3}, "no false changes in a whole day"
