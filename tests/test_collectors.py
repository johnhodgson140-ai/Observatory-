import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from engine import clock
from engine.collectors.base import FIRST_WAIT, Collector, SourceError, download, retry_after
from engine.collectors.ephemeris import EphemerisCollector
from engine.collectors.noaa import KpCollector
from engine.collectors.simbad import SimbadCollector
from engine.store.db import Database
from tests.conftest import FIXTURES
from tests.fakes import FakeInternet

REPLY = (FIXTURES / "simbad" / "made_up_reply.json").read_text("utf-8")
EMPTY = '{"metadata": [{"name": "main_id"}], "data": []}'


class Web:
    """Stands in for the internet and counts the calls."""

    def __init__(self, *replies: httpx.Response | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


class Simple(Collector):
    name = "simple"
    title = "Simple"
    interval = timedelta(minutes=5)

    def fetch(self, request: str) -> bytes:
        return download(self.client, "https://example.org/x", max_bytes=100)

    def parse(self, raw: Any) -> int:
        return int(raw)


def test_success_is_recorded(db: Database) -> None:
    source = Simple(db, Web(httpx.Response(200, content=b"42")).client)
    assert source.health().status == "waiting"
    assert source.collect() == 42
    health = source.health()
    assert health.status == "ok" and health.last_success and health.next_check
    assert health.next_check - health.last_success == timedelta(minutes=5)


def test_waits_get_longer_and_are_respected(db: Database) -> None:
    web = Web(httpx.Response(500))
    source = Simple(db, web.client)
    at = datetime(2026, 1, 1, tzinfo=UTC)
    waits = []
    for _ in range(4):
        with patch.object(clock, "now", return_value=at):
            with pytest.raises(SourceError):
                source.collect()
            calls = len(web.requests)
            with pytest.raises(SourceError, match="failed recently"):
                source.collect()
            assert len(web.requests) == calls, "must not call the source while waiting"
        due = source.health().next_check
        assert due is not None
        waits.append(due - at)
        at = due
    assert waits == [FIRST_WAIT, FIRST_WAIT * 2, FIRST_WAIT * 4, FIRST_WAIT * 8]


def test_retry_after_is_respected(db: Database) -> None:
    web = Web(httpx.Response(503, headers={"Retry-After": "7200"}))
    source = Simple(db, web.client)
    with pytest.raises(SourceError):
        source.collect()
    health = source.health()
    assert health.next_check and health.last_error_at
    assert health.next_check - health.last_error_at == timedelta(hours=2)


def test_retry_after_as_a_date() -> None:
    at = datetime(2026, 1, 1, 12, tzinfo=UTC)
    assert retry_after("Thu, 01 Jan 2026 13:00:00 GMT", at) == timedelta(hours=1)
    assert retry_after("nonsense", at) is None


def test_403_stops_until_unblocked(db: Database) -> None:
    web = Web(httpx.Response(403), httpx.Response(200, content=b"1"))
    source = Simple(db, web.client)
    with pytest.raises(SourceError):
        source.collect()
    assert source.health().status == "blocked" and source.health().next_check is None
    later = clock.now() + timedelta(days=30)
    with patch.object(clock, "now", return_value=later), pytest.raises(SourceError):
        source.collect()
    assert len(web.requests) == 1
    source.unblock()
    assert source.collect() == 1


def test_oversized_and_nonsense_replies_fail_cleanly(db: Database) -> None:
    big = Simple(db, Web(httpx.Response(200, content=b"1" * 101)).client)
    with pytest.raises(SourceError, match="more than 100 bytes"):
        big.collect()
    big.unblock()
    nonsense = Simple(db, Web(httpx.Response(200, content=b"<html>")).client)
    with pytest.raises(SourceError, match="unexpected reply"):
        nonsense.collect()


def test_damaged_ephemeris_is_thrown_away(db: Database, tmp_path: Path) -> None:
    source = EphemerisCollector(db, Web(httpx.Response(200, content=b"no")).client, tmp_path)
    with pytest.raises(SourceError, match="damaged"):
        source.collect()
    assert not source.path.exists() and not list(tmp_path.glob("*.part"))


def test_simbad_uses_a_mirror_then_the_cache(db: Database) -> None:
    web = Web(httpx.Response(404), httpx.Response(200, text=REPLY))
    source = SimbadCollector(db, web.client)
    found = source.lookup("Test's  Star")
    assert found and (found.ra, found.dec, found.magnitude) == (120.5, -10.25, 7.1)
    assert [r.url.host for r in web.requests] == ["simbad.cds.unistra.fr", "simbad.cfa.harvard.edu"]
    assert "'Test''s Star'" in web.requests[0].url.params["query"]
    assert source.lookup("test's star") == found
    assert len(web.requests) == 2


def test_simbad_unknown_name_is_remembered_for_a_day(db: Database) -> None:
    web = Web(httpx.Response(200, text=EMPTY))
    source = SimbadCollector(db, web.client)
    assert source.lookup("Nothing") is None and source.lookup("Nothing") is None
    assert len(web.requests) == 1
    with patch.object(clock, "now", return_value=clock.now() + timedelta(days=2)):
        source.lookup("Nothing")
    assert len(web.requests) == 2


@pytest.mark.parametrize(
    "bad",
    [
        "<html>",
        "[]",
        REPLY.replace("120.5", "420.5"),
        REPLY.replace("120.5", "null"),
        REPLY.replace("120.5", "NaN"),
    ],
)
def test_simbad_refuses_bad_replies(db: Database, bad: str) -> None:
    source = SimbadCollector(db, Web(httpx.Response(200, text=bad)).client)
    with pytest.raises(SourceError):
        source.lookup("x")
    assert db.one("SELECT * FROM simbad_cache") is None


def test_simbad_missing_brightness_is_null(db: Database) -> None:
    source = SimbadCollector(db, Web(httpx.Response(500)).client)
    found = source.parse(REPLY.replace("7.1", "NaN"))
    assert found and found.magnitude is None and math.isfinite(found.ra)


def test_database_reopens_without_repeating_migrations(tmp_path: Path) -> None:
    first = Database(tmp_path / "a.sqlite3")
    version = first.version
    mode = first.one("PRAGMA journal_mode")
    first.close()
    second = Database(tmp_path / "a.sqlite3")
    assert second.version == version == 6 and mode and mode[0] == "wal"
    second.close()


def test_stopping_is_not_a_failure(tmp_path: Path) -> None:
    """It used to leave a source in trouble the next time the engine started."""
    client = FakeInternet().client
    db = Database(tmp_path / "x.sqlite3")
    source = KpCollector(db, client)
    client.close()
    with pytest.raises(SourceError, match="stopping"):
        source.collect()
    assert source.health().status == "waiting"
    db.close()
