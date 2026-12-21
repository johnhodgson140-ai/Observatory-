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
        self, message: str, *, blocked: bool = False, retry_after: timedelta | None = None
    ) -> None:
        super().__init__(message)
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


def download(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    params: dict[str, str] | None = None,
    to_file: Path | None = None,
    max_seconds: float = 30,
    timeout: float = 12,
) -> bytes:
    """GET with a size limit. With `to_file` the body goes to disk and b"" is returned."""
    deadline = time.monotonic() + max_seconds
    try:
        with client.stream("GET", url, params=params, timeout=timeout) as reply:
            if reply.status_code != 200:
                raise SourceError(
                    f"{httpx.URL(url).host} replied {reply.status_code}",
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
                        raise SourceError(f"{httpx.URL(url).host} sent more than {max_bytes} bytes")
                    if time.monotonic() > deadline:
                        raise SourceError(f"{httpx.URL(url).host} was too slow")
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
            return b"".join(chunks)
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise SourceError(f"{httpx.URL(url).host} could not be reached: {reason}") from exc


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

    def collect(self, request: str = "") -> Any:
        """Fetch and parse, keep the health record, and refuse while backing off."""
        with self._guard:
            self._check_allowed()
            try:
                result = self.parse(self.fetch(request))
            except SourceError as exc:
                self._failed(exc)
                raise
            except Exception as exc:
                # An unexpected reply must not take anything else down with it.
                log.exception("%s: unexpected failure", self.name)
                error = SourceError(f"unexpected reply ({type(exc).__name__})")
                self._failed(error)
                raise error from exc
            self._succeeded()
            return result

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

    def _succeeded(self) -> None:
        at = clock.now()
        due = clock.iso(at + self.interval) if self.interval else None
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
