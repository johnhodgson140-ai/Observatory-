"""The event log. General on purpose: later projects can add their own event types."""

import base64
import binascii
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from engine import clock
from engine.api.models import EarthPlace, Event, SkyPlace
from engine.config import Config
from engine.events.scoring import Relevance, excitement, rarity
from engine.store.db import Database

HISTORY = timedelta(days=365)
# These say what an event is. The score alone changing does not make an event "updated".
CONTENT = ("title", "summary", "status", "started_at", "peak_at", "ended_at", "earth", "sky",
           "source_url", "details")  # fmt: skip


@dataclass(frozen=True)
class Draft:
    """What a source told us, before it is scored and stored."""

    source: str
    key: str  # the source's own ID for this event
    type: str
    title: str
    summary: str
    strength: float
    strength_reason: str
    started_at: datetime | None
    original: Any  # the source's own data, kept as evidence
    source_url: str
    kind: str = "event"  # used in "strongest ... in 7 days"
    domain: str = "sky"
    status: str = "confirmed"
    peak_at: datetime | None = None
    ended_at: datetime | None = None
    earth: EarthPlace | None = None
    sky: SkyPlace | None = None
    relevance: Relevance | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Change:
    seq: int
    kind: str
    event: Event


class BadCursor(ValueError):
    pass


def event_id(source: str, key: str) -> str:
    digest = hashlib.sha256(f"{source}\n{key}".encode()).digest()
    return "evt_" + base64.b32encode(digest[:15]).decode()


class EventLog:
    def __init__(self, db: Database, config: Config) -> None:
        self.db = db
        self.config = config

    def save(self, draft: Draft) -> str:
        """Returns 'created', 'updated' or 'unchanged'. The same key is always the same event."""
        now = clock.now()
        key = event_id(draft.source, draft.key)
        original = json.dumps(draft.original, ensure_ascii=False, sort_keys=True)
        with self.db.transaction() as db:
            row = db.execute("SELECT body FROM events WHERE id = ?", (key,)).fetchone()
            before = Event.model_validate_json(row["body"]) if row else None
            when = draft.peak_at or draft.started_at or (before.detected_at if before else now)
            history = [
                (datetime.fromisoformat(r["sort_time"]), r["strength"])
                for r in db.execute(
                    "SELECT sort_time, strength FROM events WHERE type = ? AND id != ? "
                    "AND status != 'retracted' AND sort_time >= ? AND sort_time < ?",
                    (draft.type, key, clock.iso(when - HISTORY), clock.iso(when)),
                )
            ]
            weights = self.config.scoring
            rare = rarity(draft.strength, history, when, draft.kind, weights.history_needed)
            score, reasons = excitement(
                draft.strength, draft.strength_reason, rare, draft.relevance, draft.status, weights
            )
            after = Event.model_validate(
                {
                    "id": key,
                    "domain": draft.domain,
                    "type": draft.type,
                    "title": draft.title,
                    "summary": draft.summary,
                    "status": draft.status,
                    "started_at": draft.started_at,
                    "peak_at": draft.peak_at,
                    "ended_at": draft.ended_at,
                    "detected_at": before.detected_at if before else now,
                    "earth": draft.earth,
                    "sky": draft.sky,
                    "excitement": score,
                    "excitement_reasons": reasons,
                    "favourite": False,  # worked out from the config file when read
                    "source": draft.source,
                    "source_url": draft.source_url,
                    "details": draft.details,
                }
            )
            body = after.model_dump_json()
            # Compare the stored form, so rounding of times cannot look like a change.
            after = Event.model_validate_json(body)
            if before and all(getattr(before, f) == getattr(after, f) for f in CONTENT):
                return "unchanged"
            kind = "updated" if before else "created"
            db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET status = excluded.status, "
                "sort_time = excluded.sort_time, strength = excluded.strength, "
                "updated_at = excluded.updated_at, body = excluded.body, "
                "original = excluded.original",
                (key, draft.source, draft.key, draft.type, draft.status, clock.iso(when),
                 draft.strength, clock.iso(now), body, original),
            )  # fmt: skip
            db.execute(
                "INSERT INTO event_changes (event_id, kind, at, body, original) "
                "VALUES (?, ?, ?, ?, ?)",
                (key, kind, clock.iso(now), body, original),
            )
            return kind

    def retract(self, source: str, key: str, why: str) -> None:
        """Mark as withdrawn. Nothing is ever deleted."""
        now = clock.now()
        ident = event_id(source, key)
        with self.db.transaction() as db:
            row = db.execute("SELECT * FROM events WHERE id = ?", (ident,)).fetchone()
            if row is None or row["status"] == "retracted":
                return
            event = Event.model_validate_json(row["body"])
            event.status = "retracted"
            event.summary = why
            event.excitement = 0.0
            event.excitement_reasons = ["withdrawn by its source"]
            body = event.model_dump_json()
            db.execute(
                "UPDATE events SET status = 'retracted', body = ?, updated_at = ? WHERE id = ?",
                (body, clock.iso(now), ident),
            )
            db.execute(
                "INSERT INTO event_changes (event_id, kind, at, body, original) "
                "VALUES (?, 'updated', ?, ?, ?)",
                (ident, clock.iso(now), body, row["original"]),
            )

    # ---- reading

    def _read(self, body: str) -> Event:
        event = Event.model_validate_json(body)
        event.favourite = event.type in self.config.favourites.event_types
        return event

    def get(self, ident: str) -> Event | None:
        row = self.db.one("SELECT body FROM events WHERE id = ?", ident)
        return self._read(row["body"]) if row else None

    def by_key(self, source: str, key: str) -> Event | None:
        return self.get(event_id(source, key))

    def original(self, source: str, key: str) -> Any:
        """The source's own data for one event, or None."""
        row = self.db.one("SELECT original FROM events WHERE id = ?", event_id(source, key))
        return json.loads(row["original"]) if row else None

    def of_type(self, kind: str, since: datetime) -> list[tuple[str, Event, Any]]:
        rows = self.db.all(
            "SELECT source_key, body, original FROM events WHERE type = ? AND sort_time >= ? "
            "ORDER BY sort_time",
            kind,
            clock.iso(since),
        )
        return [(r["source_key"], self._read(r["body"]), json.loads(r["original"])) for r in rows]

    def page(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        types: Sequence[str] = (),
        status: str | None = None,
        favourite: bool | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[Event], str | None]:
        where, args = ["1"], []
        if since:
            where.append("sort_time >= ?")
            args.append(clock.iso(since))
        if until:
            where.append("sort_time < ?")
            args.append(clock.iso(until))
        if types:
            where.append(f"type IN ({', '.join('?' * len(types))})")
            args += types
        if status:
            where.append("status = ?")
            args.append(status)
        if favourite is not None:
            liked = self.config.favourites.event_types
            marks = ", ".join("?" * len(liked))
            where.append(f"type {'IN' if favourite else 'NOT IN'} ({marks})")
            args += liked
        if cursor:
            where.append("(sort_time, id) < (?, ?)")
            args += self._open_cursor(cursor)
        rows = self.db.all(
            # Only fixed text and question marks go into the statement.
            f"SELECT id, sort_time, body FROM events WHERE {' AND '.join(where)} "  # noqa: S608
            "ORDER BY sort_time DESC, id DESC LIMIT ?",
            *args,
            limit + 1,
        )
        more = None
        if len(rows) > limit:
            last = rows[limit - 1]
            more = base64.urlsafe_b64encode(f"{last['sort_time']}|{last['id']}".encode()).decode()
        return [self._read(r["body"]) for r in rows[:limit]], more

    @staticmethod
    def _open_cursor(cursor: str) -> tuple[str, str]:
        try:
            when, ident = base64.urlsafe_b64decode(cursor).decode().split("|")
        except (binascii.Error, ValueError) as exc:
            raise BadCursor("cursor is not valid") from exc
        return when, ident

    def newest_seq(self) -> int:
        row = self.db.one("SELECT max(seq) AS seq FROM event_changes")
        return int(row["seq"] or 0) if row else 0

    def changes_after(self, seq: int, limit: int = 100) -> list[Change]:
        rows = self.db.all(
            "SELECT * FROM event_changes WHERE seq > ? ORDER BY seq LIMIT ?", seq, limit
        )
        return [Change(r["seq"], r["kind"], self._read(r["body"])) for r in rows]
