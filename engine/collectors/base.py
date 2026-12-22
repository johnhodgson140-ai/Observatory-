"""What every data source has in common: polite fetching, back-off and a health report."""

import logging
import os
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx

from engine import __version__, clock
from engine.store.db import Database

log = logging.getLogger(__name__)
USER_AGENT = f"observatory-engine/{__version__} (private, non-commercial)"
FIRST_WAIT = timedelta(minutes=1)
LONGEST_WAIT = timedelta(hours=6)


class SourceError(Exception):
    """A source failed. `retry_after` is what the source itself asked for."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        blocked: bool = False,
        retry_after: timedelta | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status  # the HTTP status, if there was a reply
        self.blocked = blocked
        self.retry_after = retry_after


def retry_after(header: str | None, at: datetime) -> timedelta | None:
    if not header:
        return None
    if header.strip().isdigit():
        return timedelta(seconds=min(int(header), 7 * 86400))
    try:
        until = parsedate_to_datetime(header)
    except ValueError:
        return None
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return max(until - at, timedelta(0))


@dataclass(frozen=True)
class Fetched:
    """`changed` is False when the source said 304, "nothing new"."""

    changed: bool
    body: bytes = b""
    etag: str | None = None
    last_modified: str | None = None


def request(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    params: dict[str, str] | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    headers: dict[str, str] | None = None,
    to_file: Path | None = None,
    max_seconds: float = 30,
    timeout: float = 12,
    follow: bool = False,
) -> Fetched:
    """GET with size and time limits. With `to_file` the body goes to disk instead."""
    deadline = time.monotonic() + max_seconds
    host = httpx.URL(url).host
    headers = dict(headers or {})
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        with client.stream(
            "GET", url, params=params, headers=headers, timeout=timeout, follow_redirects=follow
        ) as reply:
            if reply.status_code == 304 and (etag or last_modified):
                return Fetched(changed=False)
            if reply.status_code != 200:
                raise SourceError(
                    f"{host} replied {reply.status_code}",
                    status=reply.status_code,
                    blocked=reply.status_code == 403,
                    retry_after=retry_after(reply.headers.get("Retry-After"), clock.now()),
                )
            size = 0
            chunks: list[bytes] = []
            handle = to_file.open("wb") if to_file else None
            try:
                for chunk in reply.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise SourceError(f"{host} sent more than {max_bytes} bytes")
                    if time.monotonic() > deadline:
                        raise SourceError(f"{host} was too slow")
                    if handle:
                        handle.write(chunk)
                    else:
                        chunks.append(chunk)
                if handle:
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                if handle:
                    handle.close()
            return Fetched(
                changed=True,
                body=b"".join(chunks),
                etag=reply.headers.get("ETag"),
                last_modified=reply.headers.get("Last-Modified"),
            )
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise SourceError(f"{host} could not be reached: {reason}") from exc


def download(client: httpx.Client, url: str, *, max_bytes: int, **options: Any) -> bytes:
    return request(client, url, max_bytes=max_bytes, **options).body


@dataclass(frozen=True)
class Health:
    name: str
    title: str
    status: str
    last_success: datetime | None
    last_error_at: datetime | None
    last_error: str | None
    next_check: datetime | None


class Collector(ABC):
    """`interval` is None for a source that is fetched once, or only when somebody asks."""

    name: ClassVar[str]
    title: ClassVar[str]
    interval: ClassVar[timedelta | None] = None

    def __init__(self, db: Database, client: httpx.Client, *, enabled: bool = True) -> None:
        self.db = db
        self.client = client
        self.enabled = enabled
        self._guard = threading.Lock()

    @abstractmethod
    def fetch(self, request: str) -> Any:
        """Talk to the source. Raises SourceError."""

    @abstractmethod
    def parse(self, raw: Any) -> Any:
        """Check and convert the reply. Uses no network, so it can be tested offline."""

    def store(self, result: Any) -> None:  # noqa: B027
        """Save what was parsed. A failure here counts as a failed check."""

    def collect(self, request: str = "") -> Any:
        """Fetch, parse and store, keep the health record, and refuse while backing off."""
        with self._guard:
            self._check_allowed()
            try:
                result = self.parse(self.fetch(request))
                self.store(result)
            except SourceError as exc:
                self._check_open()
                self._failed(exc)
                raise
            except Exception as exc:
                self._check_open()
                # An unexpected reply must not take anything else down with it.
                log.exception("%s: unexpected failure", self.name)
                error = SourceError(f"unexpected reply ({type(exc).__name__})")
                self._failed(error)
                raise error from exc
            self._succeeded()
            return result

    def _check_open(self) -> None:
        """A download cut off by stopping the engine is not the source's fault."""
        if self.client.is_closed:
            raise SourceError("the engine is stopping") from None

    def _row(self) -> Any:
        return self.db.one("SELECT * FROM source_status WHERE name = ?", self.name)

    def _check_allowed(self) -> None:
        if not self.enabled:
            raise SourceError(f"{self.title} is turned off in config.toml")
        row = self._row()
        if row and row["status"] == "blocked":
            raise SourceError(f"{self.title} refused access. See README.md", blocked=True)
        due = clock.parse(row["next_check"]) if row else None
        if row and row["failures"] and due and clock.now() < due:
            raise SourceError(f"{self.title} failed recently. Next try after {clock.iso(due)}")

    def pause_after_success(self) -> timedelta | None:
        return self.interval

    def _succeeded(self) -> None:
        at = clock.now()
        wait = self.pause_after_success()
        due = clock.iso(at + wait) if wait else None
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO source_status (name, status, last_success, next_check) "
                "VALUES (?, 'ok', ?, ?) ON CONFLICT (name) DO UPDATE SET status = 'ok', "
                "last_success = excluded.last_success, failures = 0, "
                "next_check = excluded.next_check",
                (self.name, clock.iso(at), due),
            )

    def _failed(self, exc: SourceError) -> None:
        at = clock.now()
        row = self._row()
        failures = (row["failures"] if row else 0) + 1
        wait = min(FIRST_WAIT * 2 ** min(failures - 1, 12), LONGEST_WAIT)
        if exc.retry_after:
            wait = max(wait, exc.retry_after)
        status = "blocked" if exc.blocked else "error"
        due = None if exc.blocked else clock.iso(at + wait)
        log.warning("%s: %s (failure %d)", self.name, exc, failures)
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO source_status "
                "(name, status, last_error_at, last_error, failures, next_check) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET "
                "status = excluded.status, last_error_at = excluded.last_error_at, "
                "last_error = excluded.last_error, failures = excluded.failures, "
                "next_check = excluded.next_check",
                (self.name, status, clock.iso(at), str(exc), failures, due),
            )

    def is_late(self) -> bool:
        """True when a regular source has not been read for three times its interval."""
        if not self.enabled or self.interval is None:
            return False
        last = self.health().last_success
        return last is None or clock.now() - last > 3 * self.interval

    def unblock(self) -> None:
        with self.db.transaction() as db:
            db.execute(
                "UPDATE source_status SET status = 'waiting', failures = 0, next_check = NULL "
                "WHERE name = ?",
                (self.name,),
            )

    def health(self) -> Health:
        row = self._row()
        status = "off" if not self.enabled else row["status"] if row else "waiting"
        return Health(
            name=self.name,
            title=self.title,
            status=status,
            last_success=clock.parse(row["last_success"]) if row else None,
            last_error_at=clock.parse(row["last_error_at"]) if row else None,
            last_error=row["last_error"] if row else None,
            next_check=clock.parse(row["next_check"]) if row and self.enabled else None,
        )
