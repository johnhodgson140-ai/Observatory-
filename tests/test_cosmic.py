"""Stage 4's acceptance test: real LIGO alerts, replayed. Then the live connection."""

import contextlib
import gzip
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from engine.collectors.gcn import HEARTBEAT, GcnCollector
from engine.events.cosmic import (
    EINSTEIN_PROBE,
    GCN,
    ICECUBE,
    LVK,
    SNEWS,
    read_notice,
    record_notice,
    to_draft,
)
from engine.keys import Keys, load_keys
from engine.service import Engine
from tests.conftest import FIXTURES, make_config
from tests.fakes import FakeInternet

KEYS = Keys.model_validate({"gcn_client_id": "an-id", "gcn_client_secret": "very-secret"})


def raw(name: str) -> bytes:
    path = FIXTURES / "gcn" / name
    return gzip.decompress(path.read_bytes()) if name.endswith(".gz") else path.read_bytes()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    made = Engine(make_config("greenwich", tmp_path), FakeInternet().client, KEYS)
    yield made
    made.close()


def play(engine: Engine, topic: str, message: bytes) -> str | None:
    notice = read_notice(topic, message)
    return record_notice(engine.db, engine.events, notice) if notice else None


def log_of(engine: Engine) -> list[Any]:
    return engine.events.page(types=["cosmic_alert"])[0]


# ---------------------------------------------------------------- the acceptance test


def test_real_alert_updated_then_withdrawn(engine: Engine) -> None:
    """S250720j, sent on 20 July 2025: one event, changed by its second message, then retracted."""
    play(engine, LVK, raw("S250720j_1_preliminary.json"))
    (first,) = log_of(engine)
    assert first.status == "candidate"
    assert first.started_at == datetime(2025, 7, 20, 2, 15, 8, tzinfo=UTC)
    assert "Fermi" in first.summary and "about once in" in first.summary

    play(engine, LVK, raw("S250720j_2_preliminary.json"))
    (second,) = log_of(engine)
    assert second.id == first.id and second.detected_at == first.detected_at
    assert second.details["notice_time"] == "2025-07-20T02:21:49Z" != first.details["notice_time"]

    play(engine, LVK, raw("S250720j_3_retraction.json"))
    (third,) = log_of(engine)
    assert third.id == first.id and third.status == "retracted" and third.excitement == 0
    assert [c.kind for c in engine.events.changes_after(0)] == ["created", "updated", "updated"]


def test_real_update_moves_the_event(engine: Engine) -> None:
    """S251112cm. The areas are the ones LIGO published in GCN Circulars 42650 and 42690."""
    play(engine, LVK, raw("S251112cm_1_preliminary.json"))
    assert log_of(engine)[0].details["checked_by_people"] is False
    play(engine, LVK, raw("S251112cm_3_initial.json.gz"))
    (before,) = log_of(engine)
    play(engine, LVK, raw("S251112cm_4_update.json.gz"))
    (after,) = log_of(engine)
    assert before.id == after.id and before.sky != after.sky
    assert before.details["area_90_square_degrees"] == pytest.approx(1220, abs=1)
    assert after.details["area_90_square_degrees"] == pytest.approx(1681, abs=1)
    assert after.details["checked_by_people"] is True and after.status == "candidate"
    assert after.details["detectors"] == ["LIGO Hanford", "LIGO Livingston", "Virgo"]
    assert "once in 6 years" in after.summary
    size = engine.db.one("SELECT max(length(original)) AS n FROM event_changes")
    assert size and size["n"] < 5000, "maps are not kept in the log"


# ---------------------------------------------------------------- order, tests and nonsense


def test_messages_in_the_wrong_order(engine: Engine) -> None:
    play(engine, LVK, raw("S250720j_2_preliminary.json"))
    play(engine, LVK, raw("S250720j_3_retraction.json"))
    assert play(engine, LVK, raw("S250720j_1_preliminary.json")) == "older"
    assert [e.status for e in log_of(engine)] == ["retracted"]


def test_withdrawal_arrives_first(engine: Engine) -> None:
    play(engine, LVK, raw("S250720j_3_retraction.json"))
    play(engine, LVK, raw("S250720j_1_preliminary.json"))
    assert log_of(engine) == []


def test_sent_twice(engine: Engine) -> None:
    for _ in range(3):
        play(engine, LVK, raw("S250720j_1_preliminary.json"))
    assert len(engine.events.changes_after(0)) == 1


@pytest.mark.parametrize("name", ["MS250720j", "TS250720j"])
def test_practice_alerts_are_ignored(name: str) -> None:
    body = {**json.loads(raw("S250720j_1_preliminary.json")), "superevent_id": name}
    assert read_notice(LVK, json.dumps(body).encode()) is None


def test_other_tests_are_ignored() -> None:
    assert read_notice(SNEWS, raw("snews_test_example.json")) is None
    ice = json.loads(raw("icecube_example.json"))
    for tense in ("test", "injection", "planned", None):
        assert read_notice(ICECUBE, json.dumps({**ice, "alert_tense": tense}).encode()) is None
    del ice["alert_tense"]
    assert read_notice(ICECUBE, json.dumps(ice).encode()) is None, "not marked as real"


def test_weak_alerts_do_not_become_events(engine: Engine) -> None:
    body = json.loads(raw("S250720j_1_preliminary.json"))
    body["event"]["significant"] = False
    assert play(engine, LVK, json.dumps(body).encode()) == "ignored"
    assert log_of(engine) == []


def test_probably_noise_scores_low() -> None:
    noisy = read_notice(LVK, raw("S251017di_1_early_warning.json"))
    better = read_notice(LVK, raw("S251112cm_1_preliminary.json"))
    assert noisy and better
    assert to_draft(noisy).strength < to_draft(better).strength
    assert "more likely to be noise" in to_draft(noisy).summary


@pytest.mark.parametrize(
    ("topic", "file", "words"),
    [
        (ICECUBE, "icecube_example.json", "neutrino"),
        (EINSTEIN_PROBE, "einstein_probe_example.json", "X-ray"),
        (SNEWS, "snews_example.json", "supernova"),
    ],
)
def test_the_other_kinds(engine: Engine, topic: str, file: str, words: str) -> None:
    play(engine, topic, raw(file))
    (event,) = log_of(engine)
    assert event.status == "candidate" and words in event.title and event.source == GCN
    body = json.loads(raw(file))
    if "ra" in body:
        assert (event.sky.ra, event.sky.dec) == (body["ra"], body["dec"])
        assert event.sky.error_radius == body["ra_dec_error"]
    else:
        assert event.sky is None


def test_icecube_retraction(engine: Engine) -> None:
    body = json.loads(raw("icecube_example.json"))
    play(engine, ICECUBE, json.dumps(body).encode())
    gone = {"alert_datetime": "2023-04-16T09:00:00Z", "alert_type": "retraction",
            "alert_tense": "current", "id": body["id"]}  # fmt: skip
    play(engine, ICECUBE, json.dumps(gone).encode())
    assert [e.status for e in log_of(engine)] == ["retracted"]


@pytest.mark.parametrize(
    "message",
    [b"", b"[]", b"{}", b"\xff\xfe", b"[" * 100_000, b'{"superevent_id": "S250720j"}',
     b'{"superevent_id": "S250720j", "alert_type": "NEW", "time_created": "2025-01-01"}'],
)  # fmt: skip
def test_nonsense_raises_value_error_only(message: bytes) -> None:
    for topic in (LVK, ICECUBE):
        with contextlib.suppress(ValueError):
            assert read_notice(topic, message) is None


def test_a_broken_map_does_not_lose_the_alert(engine: Engine) -> None:
    body = json.loads(raw("S251112cm_1_preliminary.json"))
    body["event"]["skymap"] = "QUJD" * 50
    play(engine, LVK, json.dumps(body).encode())
    (event,) = log_of(engine)
    assert event.sky is None and event.details["area_90_square_degrees"] is None


# ---------------------------------------------------------------- the live connection


def wait_for(ready: Callable[[], bool], seconds: float = 25) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.1)
    return False


def listener(engine: Engine, options: dict[str, Any]) -> tuple[GcnCollector, threading.Event, Any]:
    gcn = GcnCollector(
        engine.db, engine.client, engine.config, KEYS, engine._use_notice, options=options
    )
    stop = threading.Event()
    thread = threading.Thread(target=gcn.run, args=(stop,), daemon=True)
    thread.start()
    return gcn, stop, thread


def test_live_connection_and_catching_up(engine: Engine) -> None:
    """The real Kafka client, talking to a stand-in server on this computer."""
    from confluent_kafka import Producer

    server = Producer({"bootstrap.servers": "ignored", "test.mock.num.brokers": 1,
                       "message.max.bytes": 5_000_000})  # fmt: skip
    brokers = server.list_topics(timeout=10).brokers.values()
    address = ",".join(f"{b.host}:{b.port}" for b in brokers)

    def send(topic: str, value: bytes) -> None:
        server.produce(topic, value)
        assert server.flush(10) == 0

    for topic in (LVK, ICECUBE, EINSTEIN_PROBE, SNEWS, HEARTBEAT):
        send(topic, b"{}")
    options = {
        "bootstrap.servers": address,
        "security.protocol": "plaintext",
        "sasl.mechanisms": "PLAIN",
        "auto.offset.reset": "earliest",
        "session.timeout.ms": 6000,  # the stand-in ignores a polite goodbye
        "topic.metadata.refresh.interval.ms": 500,
    }
    gcn, stop, thread = listener(engine, options)
    # Heartbeats start at the newest one, so a new one shows the connection is ready.

    def beating() -> bool:
        send(HEARTBEAT, b"{}")
        return gcn.health().status == "ok"

    assert wait_for(beating)
    send(LVK, b"this is not JSON")
    send(LVK, raw("S251112cm_3_initial.json.gz"))
    assert wait_for(lambda: len(log_of(engine)) == 1), "a bad message must not stop the next one"
    stop.set()
    thread.join(20)
    assert not thread.is_alive()

    # Sent while the engine was off. It must arrive when it comes back.
    send(LVK, raw("S251112cm_4_update.json.gz"))
    gcn, stop, thread = listener(engine, options)
    assert wait_for(lambda: log_of(engine)[0].details["notice"] == "update")
    stop.set()
    thread.join(20)
    assert len(log_of(engine)) == 1


def token_server(status: int, body: str) -> tuple[HTTPServer, list[float]]:
    calls: list[float] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            calls.append(time.monotonic())
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


def test_a_refused_key_is_tried_once(engine: Engine, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    server, calls = token_server(400, '{"error":"invalid_client"}')
    address = f"http://127.0.0.1:{server.server_port}/token"
    options = {"sasl.oauthbearer.token.endpoint.url": address, "bootstrap.servers": "127.0.0.1:9"}
    gcn, _, thread = listener(engine, options)
    assert wait_for(lambda: gcn.health().status == "blocked")
    thread.join(20)
    assert not thread.is_alive() and len(calls) == 1
    assert "refused" in str(gcn.health().last_error)
    assert "very-secret" not in caplog.text and "very-secret" not in repr(gcn.keys)
    server.shutdown()


def test_no_internet_waits_longer_each_time(engine: Engine) -> None:
    options = {"sasl.oauthbearer.token.endpoint.url": "http://127.0.0.1:9/token",
               "bootstrap.servers": "127.0.0.1:9"}  # fmt: skip
    gcn, stop, thread = listener(engine, options)
    assert wait_for(lambda: gcn.health().status == "error")
    health = gcn.health()
    assert health.next_check and health.last_error_at
    assert (health.next_check - health.last_error_at).total_seconds() == 60
    stop.set()
    thread.join(20)
    assert not thread.is_alive()


def test_without_an_account(tmp_path: Path) -> None:
    engine = Engine(make_config(None, tmp_path), FakeInternet().client)
    engine.gcn.run(threading.Event())  # returns at once
    health = engine.gcn.health()
    assert health.status == "off" and ".env" in str(health.last_error)
    assert not engine.gcn.is_late()
    engine.close()


def test_reading_the_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GCN_CLIENT_ID", "GCN_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    assert load_keys(path).gcn_client_id is None
    path.write_text('# note\r\nGCN_CLIENT_ID = abc\r\nGCN_CLIENT_SECRET="d=e"\r\n', "utf-8-sig")
    keys = load_keys(path)
    assert keys.gcn_client_id and keys.gcn_client_id.get_secret_value() == "abc"
    assert keys.gcn_client_secret and keys.gcn_client_secret.get_secret_value() == "d=e"
    path.write_text((Path(__file__).parents[1] / ".env.example").read_text("utf-8"), "utf-8")
    assert load_keys(path).gcn_client_id is None, "an unfilled file is the same as none"
