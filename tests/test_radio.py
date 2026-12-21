"""Stage 5: solar radio. The files, scores and burst lists are real ones."""

import gzip
import io
import json
import logging
import math
import os
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from astropy.io import fits
from fastapi.testclient import TestClient
from matplotlib.dates import num2date

from engine.api.app import PREFIX, create_app
from engine.collectors.base import SourceError
from engine.collectors.callisto import read_bursts, spectrogram_id
from engine.collectors.flaresense import environment
from engine.radio.spectrum import above_quiet, draw, plot, read_name, read_spectrum
from engine.service import Engine
from tests.conftest import FIXTURES, make_config
from tests.fakes import FakeInternet, use_fake_detector
from tests.test_space_weather import Clock

FILES = FIXTURES / "callisto"
GLASGOW = "GLASGOW_20261221_120000_01.fit.gz"
FALSE_ALARM = "GLASGOW_20261112_141500_01.fit.gz"
QUIET = "Australia-ASSA_20261209_041459_63.fit.gz"
BURST = "Australia-ASSA_20261209_042959_63.fit.gz"  # a group of type III bursts at 04:41
DECEMBER = (FILES / "e-CALLISTO_2026_12.txt").read_text("utf-8")
NOW = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
World = tuple[Engine, FakeInternet, Clock]


def body(name: str) -> bytes:
    return (FILES / name).read_bytes()


@pytest.fixture
def world(tmp_path: Path, ephemeris: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setattr("engine.collectors.callisto.PAUSE", 0)
    fake, web = Clock(), FakeInternet()
    fake.time = NOW
    monkeypatch.setattr("engine.clock.now", fake)
    engine = Engine(make_config(None, tmp_path), web.client)
    engine.ephemeris.path = ephemeris
    engine.load_sky()
    use_fake_detector(engine)
    yield engine, web, fake
    engine.close()


def give(engine: Engine, *names: str) -> None:
    """Put saved files in, as if they had just been fetched."""
    engine.radio.store(engine.radio.parse(([(n, body(n)) for n in names], [])))


def bursts(engine: Engine) -> list[Any]:
    return engine.events.page(types=["solar_radio_burst"])[0]


# ---------------------------------------------------------------- reading files


def test_reading_real_files() -> None:
    s = read_spectrum(GLASGOW, body(GLASGOW))
    assert (s.lat, s.lon) == (55.9, -4.3), "west is negative"
    assert s.started_at == datetime(2026, 12, 21, 12, 0, 0, 692000, tzinfo=UTC)
    assert s.ended_at - s.started_at == timedelta(minutes=15)
    assert s.mhz[0] == 45 and 80 < s.mhz[-1] < 81 and (np.diff(s.mhz) > 0).all()
    a = read_spectrum(BURST, body(BURST))
    assert a.lat and a.lon and a.lat < 0 < a.lon, "south is negative, east is positive"


def test_the_burst_is_at_the_published_time() -> None:
    """The list says 04:41 to 04:42. The brightest moment of the file must be then."""
    s = read_spectrum(BURST, body(BURST))
    bright = above_quiet(s)[s.mhz > 40].mean(axis=0)
    peak = s.started_at + timedelta(seconds=float(s.seconds[int(bright.argmax())]))
    assert (peak.hour, peak.minute) in ((4, 41), (4, 42))


def test_axis_labels_are_true() -> None:
    s = read_spectrum(BURST, body(BURST))
    figure = plot(s)
    figure.canvas.draw()
    axes = figure.axes[0]
    ticks = [num2date(t) for t in axes.get_xticks()]
    assert ticks and all(t.second == 0 and t.minute % 3 == 0 for t in ticks)
    shown = [t.get_text() for t in axes.get_xticklabels()]
    assert shown == [f"{t:%H:%M}" for t in ticks]
    left, right = (num2date(x) for x in axes.get_xlim())
    assert abs(left - s.started_at) < timedelta(seconds=2)
    assert abs(right - s.ended_at) < timedelta(seconds=2)
    assert "UTC" in axes.get_xlabel() and "MHz" in axes.get_ylabel()
    low, high = axes.get_ylim()
    assert abs(low - s.mhz[0]) < 1 and abs(high - s.mhz[-1]) < 1
    assert draw(s).startswith(b"\x89PNG")


def remake(name: str, change: Callable[[Any], None]) -> bytes:
    with fits.open(io.BytesIO(gzip.decompress(body(name)))) as parts:
        change(parts)
        out = io.BytesIO()
        parts.writeto(out, output_verify="ignore")
    return gzip.compress(out.getvalue())


def set_header(key: str, value: Any) -> Callable[[Any], None]:
    return lambda parts: parts[0].header.__setitem__(key, value)


def cut_rows(parts: Any) -> None:
    parts[0].data = parts[0].data[:100]


def backwards(parts: Any) -> None:
    parts[1].data["TIME"][0][5] = 0


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"<html>sorry</html>",
        body(GLASGOW)[:50_000],
        gzip.compress(b"not fits" * 100),
        gzip.compress(bytes(31_000_000)),
        remake(GLASGOW, set_header("DATE-OBS", "2025/12/21")),
        remake(GLASGOW, cut_rows),
        remake(GLASGOW, backwards),
    ],
    ids=["empty", "html", "cut", "not-fits", "bomb", "wrong-date", "axes", "backwards"],
)
def test_damaged_files(bad: bytes) -> None:
    with pytest.raises(ValueError):
        read_spectrum(GLASGOW, bad)


def test_untidy_headers() -> None:
    no_time = read_spectrum(GLASGOW, remake(GLASGOW, set_header("TIME-OBS", "24:61:00")))
    assert no_time.started_at == datetime(2026, 12, 21, 12, tzinfo=UTC), "from the file name"
    no_place = read_spectrum(GLASGOW, remake(GLASGOW, set_header("OBS_LAC", "?")))
    assert no_place.lat is None and no_place.lon is None


@pytest.mark.parametrize(
    "name", ["../../x_20261221_120000_01.fit.gz", "A_20261321_120000_01.fit.gz", "x.fit.gz", ""]
)
def test_bad_names(name: str) -> None:
    with pytest.raises(ValueError):
        read_name(name)


# ---------------------------------------------------------------- the published list


def test_burst_list() -> None:
    found = read_bursts(DECEMBER)
    assert len(found.bursts) == 29
    assert found.days == {date(2026, 12, d) for d in range(1, 19)}
    first = found.bursts[0]
    assert first.start == datetime(2026, 12, 2, 12, 20, tzinfo=UTC)
    assert (first.kind, first.intensity) == ("III", 1)
    assert first.stations == ("GLASGOW", "SWISS-Landschlacht", "GERMANY-DLR")
    assert found.bursts[-1].kind is None, "--- means not classified"


def test_burst_list_oddities() -> None:
    text = (
        "Product: x\n20261201\t23:58-00:02\tII/2\tA, (B)\n20261202 junk\n"
        "20261203 25:00-25:01 III/1 A\n20261299 1:0-1:0 III A\n"
    )
    found = read_bursts(text)
    (burst,) = found.bursts
    assert burst.end - burst.start == timedelta(minutes=4) and burst.stations == ("A", "B")
    assert found.days == {date(2026, 12, 1)}, "a day it cannot read counts as not reported"
    with pytest.raises(SourceError):
        read_bursts("<html>")


# ---------------------------------------------------------------- fetching


def test_a_round_of_fetching(world: World) -> None:
    engine, web, clock = world
    engine.radio.collect()
    data = engine.spectrograms(None, None, 100)
    assert [(s.station, s.burst_check, s.burst_score) for s in data.spectrograms] == [
        ("Australia-ASSA", "no_burst", 0.0198),
        ("GLASGOW", "no_burst", 0.0218),
    ]
    assert {r.station: r.sun_altitude and r.sun_altitude > 0 for r in data.receivers} == {
        "GLASGOW": False,
        "Australia-ASSA": True,
    }
    before = web.calls.total()
    clock.time += timedelta(minutes=15)
    engine.radio.collect()
    after = [p for p in web.calls if p.endswith(".gz") and web.calls[p] > 1]
    assert not after and web.calls.total() == before + 2, "only the two lists are asked for again"


def test_night_files_are_not_fetched(world: World) -> None:
    engine, web, _ = world
    engine.radio.collect()  # now it knows where the stations are
    night = "GLASGOW_20261221_190000_01.fit.gz"
    web.replace["12/21/?P=GLASGOW"] = lambda: httpx.Response(200, text=f'<a href="{night}">x</a>')
    engine.radio.collect()
    assert not any(night in path for path in web.calls)


def test_a_first_file_from_the_night_is_dropped(world: World) -> None:
    engine, web, _ = world
    night = "GLASGOW_20261221_190000_01.fit.gz"

    def later(parts: Any) -> None:
        parts[0].header["TIME-OBS"] = "19:00:00"

    web.replace["12/21/?P=GLASGOW"] = lambda: httpx.Response(200, text=f'<a href="{night}">x</a>')
    web.replace[night] = lambda: httpx.Response(200, content=remake(GLASGOW, later))
    engine.radio.collect()
    engine.radio.collect()
    assert all(s.station != "GLASGOW" for s in engine.spectrograms(None, None, 9).spectrograms)
    assert sum(n for path, n in web.calls.items() if night in path) == 1


def test_a_bad_file_is_tried_three_times(world: World) -> None:
    engine, web, clock = world
    web.replace[GLASGOW] = lambda: httpx.Response(200, content=b"half a file")
    for _ in range(6):
        engine.radio.collect()
        clock.time += timedelta(minutes=15)
    assert sum(n for path, n in web.calls.items() if GLASGOW in path) == 3
    assert engine.radio.health().status == "ok", "the other station still works"
    assert len(engine.spectrograms(None, None, 9).spectrograms) == 1


def test_one_station_failing_does_not_stop_the_other(world: World) -> None:
    engine, web, _ = world
    web.replace["P=GLASGOW"] = lambda: httpx.Response(500)
    with pytest.raises(SourceError):
        engine.radio.collect()
    assert len(engine.spectrograms(None, None, 9).spectrograms) == 1
    assert engine.radio.health().status == "error"


def test_403_stops_everything(world: World) -> None:
    engine, web, _ = world
    web.replace["soleil"] = lambda: httpx.Response(403)
    with pytest.raises(SourceError):
        engine.radio.collect()
    assert engine.radio.health().status == "blocked" and web.calls.total() == 1


def test_many_files_come_in_batches(world: World) -> None:
    engine, web, _ = world
    names = [f"GLASGOW_20261221_{h:02}{q:02}00_01.fit.gz" for h in range(9, 15) for q in (0, 30)]
    page = "".join(f'<a href="{n}">x</a>' for n in names)
    web.replace["12/21/?P=GLASGOW"] = lambda: httpx.Response(200, text=page)
    web.replace["GLASGOW_2026"] = lambda: httpx.Response(200, content=b"x")
    engine.radio.collect()
    fetched = [p for p in web.calls if "GLASGOW_2026" in p]
    assert len(fetched) == 6 and all(p.rsplit("/", 1)[1] in names[-6:] for p in fetched)
    health = engine.radio.health()
    assert health.next_check == NOW + timedelta(seconds=5), "the rest follow at once"


def test_names_from_outside_never_reach_the_disk(world: World) -> None:
    engine, web, _ = world
    page = '<a href="../../../GLASGOW_20261221_120000_01.fit.gz">x</a>'
    web.replace["P=GLASGOW"] = lambda: httpx.Response(200, text=page)
    engine.radio.collect()
    give(engine, GLASGOW)
    names = {p.name.split(".")[0] for p in engine.radio.folder.iterdir()}
    assert all(n.startswith("spec_") for n in names)
    ident = spectrogram_id(GLASGOW)
    assert engine.radio.paths(ident)[0].read_bytes() == body(GLASGOW), "the original is unchanged"


def test_storage_limits(world: World) -> None:
    engine, _, clock = world
    clock.time = datetime(2026, 12, 9, 6, tzinfo=UTC)
    give(engine, QUIET, BURST)

    def held() -> list[str]:
        return [r["id"] for r in engine.db.all("SELECT id FROM spectrograms ORDER BY name")]

    assert len(held()) == 2
    clock.time += timedelta(days=40)
    engine.radio.tidy()
    assert held() == [spectrogram_id(BURST)], "possible bursts are kept longer"
    assert len(list(engine.radio.folder.iterdir())) == 2
    engine.radio.limit = 1000
    engine.radio.tidy()
    assert held() == [] and list(engine.radio.folder.iterdir()) == []
    assert len(bursts(engine)) == 1, "the event and its link stay"


# ---------------------------------------------------------------- bursts


def test_candidate_then_confirmed(world: World) -> None:
    engine, _, clock = world
    clock.time = datetime(2026, 12, 9, 6, tzinfo=UTC)
    give(engine, QUIET, BURST)
    (event,) = bursts(engine)
    assert event.status == "candidate" and event.title.startswith("Possible")
    assert event.details["score"] == 0.7112 and "misses some" in event.summary
    assert event.details["in_published_list"] is None
    assert "04:29 and 04:44" in event.summary

    clock.time = NOW
    engine.burst_list.collect()
    (now,) = bursts(engine)
    assert now.id == event.id and now.status == "confirmed" and now.excitement > event.excitement
    assert now.started_at == datetime(2026, 12, 9, 4, 41, tzinfo=UTC)
    assert now.details["published"][0]["type"] == "IIIG"
    assert now.details["published"][0]["stations"] == 9
    shown = engine.spectrograms("Australia-ASSA", NOW - timedelta(days=30), 9).spectrograms
    assert [s.event_ids for s in shown] == [[now.id], []]

    changes = engine.events.newest_seq()
    engine.burst_list.collect()
    assert engine.events.newest_seq() == changes, "the same list again is not news"


def test_not_in_the_list(world: World) -> None:
    engine, _, clock = world
    clock.time = datetime(2026, 11, 12, 15, tzinfo=UTC)
    give(engine, FALSE_ALARM)
    clock.time = NOW
    engine.burst_list.collect()
    (event,) = bursts(engine)
    assert event.status == "candidate", "the list misses bursts too, so this is not a withdrawal"
    assert event.details["in_published_list"] is False and "does not have it" in event.summary


def test_a_confirmation_can_be_taken_back(world: World) -> None:
    engine, web, clock = world
    clock.time = datetime(2026, 12, 9, 6, tzinfo=UTC)
    give(engine, BURST)
    engine.burst_list.collect()
    assert bursts(engine)[0].status == "confirmed"
    without = "\n".join(x for x in DECEMBER.splitlines() if "04:41" not in x)
    web.replace["2026_12.txt"] = lambda: httpx.Response(200, text=without)
    engine.burst_list.collect()
    assert bursts(engine)[0].status == "candidate"


def test_other_stations_do_not_confirm(world: World) -> None:
    engine, web, clock = world
    clock.time = datetime(2026, 12, 9, 6, tzinfo=UTC)
    changed = DECEMBER.replace("Australia-ASSA", "ELSEWHERE")
    web.replace["2026_12.txt"] = lambda: httpx.Response(200, text=changed)
    engine.burst_list.collect()
    give(engine, BURST)
    assert bursts(engine)[0].status == "candidate"


# ---------------------------------------------------------------- the detector program


@pytest.mark.parametrize("fault", ["crash", "nonsense", "one_missing", "impossible"])
def test_a_broken_detector(world: World, fault: str) -> None:
    engine, _, clock = world
    use_fake_detector(engine, fault)
    engine.radio.collect()
    assert engine.radio.health().status == "ok", "spectra still arrive"
    assert engine.detector.health().status == "error"
    assert {s.burst_check for s in engine.spectrograms(None, None, 9).spectrograms} == {"waiting"}
    use_fake_detector(engine)
    clock.time += timedelta(minutes=15)
    engine.radio.collect()
    assert {s.burst_check for s in engine.spectrograms(None, None, 9).spectrograms} == {"no_burst"}


def test_a_stuck_detector(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, _, _ = world
    monkeypatch.setattr("engine.collectors.flaresense.TIME_LIMIT", 0.01)
    engine.radio.collect()
    assert "took more than" in str(engine.detector.health().last_error)


def test_unreadable_for_the_detector(world: World) -> None:
    engine, _, _ = world
    use_fake_detector(engine, "unreadable")
    engine.radio.collect()
    assert {s.burst_check for s in engine.spectrograms(None, None, 9).spectrograms} == {"failed"}


def test_not_installed(world: World) -> None:
    engine, web, _ = world
    engine.detector.ready = False
    engine.radio.collect()
    assert {s.burst_check for s in engine.spectrograms(None, None, 9).spectrograms} == {"off"}
    health = engine.detector.health()
    assert health.status == "off" and "README" in str(health.last_error)
    assert engine.health().status == "ok"
    assert not any("huggingface" in p or "model" in p for p in web.calls)


def test_a_changed_model_is_refused(world: World) -> None:
    engine, web, _ = world
    engine.detector.model.unlink()
    web.replace["huggingface"] = lambda: httpx.Response(200, content=b"something else")
    engine.radio.collect()
    assert "not the expected one" in str(engine.detector.health().last_error)
    assert list(engine.detector.model.parent.iterdir()) == []


def test_the_detector_gets_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GCN_CLIENT_SECRET", "very-secret")
    assert "very-secret" not in environment().values() and "PATH" in environment()


def test_the_real_model(caplog: pytest.LogCaptureFixture) -> None:
    """Runs when the detector is installed and its model has been fetched."""
    pytest.importorskip("torch")
    from engine.radio.detector import TEMPERATURE, load, prepare

    folder = Path(os.environ.get("FLARESENSE_MODEL", Path(__file__).parents[1] / "data/models"))
    path = folder if folder.is_file() else next(folder.glob("flaresense-*.ckpt"), None)
    if path is None:
        pytest.skip("the model has not been fetched")
    logging.getLogger().setLevel(logging.INFO)
    model = load(path)
    for name, score in json.loads((FILES / "scores.json").read_text("utf-8")).items():
        output = float(model(prepare(read_spectrum(name, body(name)))).item())
        assert 1 / (1 + math.exp(-output / TEMPERATURE)) == pytest.approx(score, abs=0.002)


# ---------------------------------------------------------------- the API


def test_api(world: World) -> None:
    engine, _, _ = world
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")
    path = f"{PREFIX}/radio/spectrograms"
    assert client.get(path).json()["error"]["code"] == "source_unavailable"
    engine.radio.collect()
    reply = client.get(path).json()
    assert reply["meta"]["stale"] is False and len(reply["data"]["spectrograms"]) == 2
    first = reply["data"]["spectrograms"][0]
    image = client.get(first["image_url"])
    assert image.headers["content-type"] == "image/png" and image.content.startswith(b"\x89PNG")
    for name in ("glasgow", "GLASGOW_01"):
        found = client.get(f"{path}?station={name}").json()["data"]
        assert [s["station"] for s in found["spectrograms"]] == ["GLASGOW"]
    assert client.get(f"{path}?station=NOWHERE").json()["error"]["code"] == "station_not_found"
    assert client.get(f"{path}?since=2026-12-21T22:00:00Z").json()["data"]["spectrograms"] == []
    assert client.get(f"{path}?since=yesterday").status_code == 400
    assert client.get(f"{path}/spec_NONE/image").status_code == 404
    assert client.get(f"{path}/..%2F..%2Fengine.sqlite3/image").status_code == 404
