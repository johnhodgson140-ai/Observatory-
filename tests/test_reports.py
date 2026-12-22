"""PDF reports."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from engine.api.app import PREFIX, create_app
from engine.errors import ApiError
from engine.service import Engine
from tests.conftest import make_config
from tests.fakes import FakeInternet, FakeModel, made_up_fits, say
from tests.test_space_weather import Clock

NOW = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
MONTH = {"since": "2026-11-20T00:00:00Z", "until": "2026-12-22T00:00:00Z"}


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    clock = Clock()
    clock.time = NOW
    monkeypatch.setattr("engine.clock.now", clock)
    made = Engine(make_config(None, tmp_path, jarvis={"enabled": True}), FakeInternet().client)
    made.photos.folder.mkdir()
    (made.photos.folder / "RingNebulaM5261218230121.FITS").write_bytes(made_up_fits())
    for source in (made.sun_images, made.flares, made.kp, made.alerts, made.fireballs,
                   made.asteroids, made.photos, made.photos):  # fmt: skip
        source.collect()
    yield made
    made.close()


def read(engine: Engine, ident: str) -> tuple[str, int]:
    pdf = PdfReader(engine.reports.file(ident))
    text = " ".join(" ".join(p.extract_text() for p in pdf.pages).split())
    return text, sum(len(p.images) for p in pdf.pages)


def make(engine: Engine, title: str | None = None, **options: Any) -> str:
    since, until = (datetime.fromisoformat(MONTH[k]) for k in ("since", "until"))
    report = engine.reports.create(title, since, until, explain=options.get("explain", False))
    engine.reports.make(report.id)
    assert engine.reports.get(report.id).status == "ready"
    return report.id


def test_report(engine: Engine) -> None:
    text, pictures = read(engine, make(engine, "My month"))
    order = [text.index(p) for p in (
        "My month", "From 20 November 2026, 00:00 UTC to 22 December 2026", "Confirmed",
        "M2.1 solar flare", "Candidates: not confirmed", "Chance of aurora", "Pictures",
        "AI explanation Not asked for.", "What may be missing", "Sources and credits",
    )]  # fmt: skip
    assert order == sorted(order), "facts, candidates and explanation are kept apart"
    assert "https://www.spaceweather.gov/products/goes-x-ray-flux" in text
    assert "evt_" in text and "Courtesy of NASA/SDO" in text
    assert "My photo of Ring Nebula, taken 18 December 2026, 23:01 UTC." in text
    assert "Smithsonian" in text and pictures >= 2
    assert "simbad" not in text.lower() or "worked" in text


def test_ai_part_is_checked_and_marked(engine: Engine) -> None:
    def talk(_: str, question: str, *__: Any) -> Any:
        number = next(line for line in question.splitlines() if "M2.1 solar flare" in line)
        ident = number.split('"id": "')[1].split('"')[0]
        return say(("The M2.1 flare peaked at 20:41 UTC.", [ident]), ("It was 99 km.", [ident]))

    engine.jarvis.model = FakeModel(talk, {"results": [{"number": 1, "supported": True}]})
    text, _ = read(engine, make(engine, explain=True))
    part = text[text.index("AI explanation") :]
    assert "Written by an AI (gpt-6.2-sol)" in part and "It can still be wrong" in part
    assert "The M2.1 flare peaked at 20:41 UTC. From: M2.1 solar flare" in part
    assert "99 km" not in part


def test_report_survives_a_broken_ai(engine: Engine) -> None:
    def broken(*_: Any) -> Any:
        raise ApiError(503, "jarvis_limit", "Your limit has been reached.")

    engine.jarvis.model = FakeModel(broken)
    ident = make(engine, explain=True)
    assert "Not included. Your limit has been reached." in read(engine, ident)[0]
    assert "limit" in str(engine.reports.get(ident).message)


def test_empty_and_odd_text(engine: Engine) -> None:
    old = datetime(2020, 1, 1, tzinfo=UTC)
    report = engine.reports.create("<b>x</b> & <img src='/etc/passwd'/> é 𝕏", old,
                                   old + timedelta(days=1), explain=False)  # fmt: skip
    engine.reports.make(report.id)
    text, pictures = read(engine, report.id)
    assert "<b>x</b> & <img src='/etc/passwd'/>" in text and pictures == 0
    assert text.count("None in this time range.") == 3


def test_failure_and_restart(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    since = NOW - timedelta(days=1)
    waiting = engine.reports.create(None, since, NOW, explain=False)
    monkeypatch.setattr(engine.reports, "_build", lambda *_: 1 / 0)
    engine.reports.make(waiting.id)
    assert engine.reports.get(waiting.id).status == "failed"
    with pytest.raises(ApiError):
        engine.reports.file(waiting.id)
    cut_off = engine.reports.create(None, since, NOW, explain=False)
    again = type(engine.reports)(engine)
    assert again.get(cut_off.id).status == "pending", "other commands leave it alone"
    again.start()
    again.close()
    assert again.get(cut_off.id).status == "failed" and "stopped" in str(
        again.get(cut_off.id).message
    )


def test_api(engine: Engine) -> None:
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")
    report = client.post(f"{PREFIX}/reports", json=MONTH).json()["data"]
    assert report["status"] == "pending" and report["pdf_url"] is None
    assert report["title"] == "20 November 2026 to 22 December 2026"
    assert client.get(f"{PREFIX}/reports/{report['id']}.pdf").status_code == 404
    engine.reports.make(report["id"])
    ready = client.get(f"{PREFIX}/reports/{report['id']}").json()["data"]
    pdf = client.get(ready["pdf_url"])
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
    assert [r["id"] for r in client.get(f"{PREFIX}/reports").json()["data"]["reports"]] == [
        report["id"]
    ]
    far = {"since": "0001-01-01T00:00:00+14:00", "until": "0001-01-02T00:00:00+14:00"}
    for bad in (far, {**MONTH, "until": MONTH["since"]}, {**MONTH, "since": "2020-01-01T00:00:00Z"},
                {"since": MONTH["since"]}):  # fmt: skip
        assert client.post(f"{PREFIX}/reports", json=bad).status_code == 400
    assert client.post(f"{PREFIX}/reports", content="{}").status_code == 400
    missing = client.get(f"{PREFIX}/reports/rep_x")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "report_not_found"
    assert client.get(f"{PREFIX}/reports/..%2Fengine.sqlite3").status_code == 404


def test_made_in_the_background(engine: Engine) -> None:
    engine.reports.start()
    report = engine.reports.create(None, NOW - timedelta(days=1), NOW, explain=False)
    engine.reports.close()  # waits for work already asked for
    assert engine.reports.get(report.id).status == "ready"
