"""CelesTrak: satellite orbits in the OMM format, as CSV.

Its usage policy is strict. Each group at most once every 2 hours, and stop at any reply other
than 200 until a person has looked. The old TLE format is not used: it cannot hold catalogue
numbers above 99999, which have been in use since July 2026.
"""

import contextlib
import csv
import io
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field, ValidationError

from engine import clock
from engine.collectors.base import Collector, SourceError, request
from engine.config import Config
from engine.store.db import Database

log = logging.getLogger(__name__)
URL = "https://celestrak.org/NORAD/elements/gp.php"
MAX_BYTES = 5_000_000
AT_MOST_EVERY = timedelta(hours=2)
AFTER_FAILURE = timedelta(minutes=15)
FIELDS = {
    "OBJECT_NAME", "OBJECT_ID", "EPOCH", "MEAN_MOTION", "ECCENTRICITY", "INCLINATION",
    "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY", "EPHEMERIS_TYPE",
    "CLASSIFICATION_TYPE", "NORAD_CAT_ID", "ELEMENT_SET_NO", "REV_AT_EPOCH", "BSTAR",
    "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
}  # fmt: skip


def _utc(value: Any) -> Any:
    when = datetime.fromisoformat(value) if isinstance(value, str) else value
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when


class Orbit(BaseModel):
    """One satellite. `fields` is the row exactly as CelesTrak sent it."""

    name: str = Field(min_length=1, max_length=60)
    norad_id: int = Field(ge=1, le=999_999_999)
    epoch: Annotated[AwareDatetime, BeforeValidator(_utc)]
    mean_motion: float = Field(gt=0, lt=20)  # turns around the Earth a day
    eccentricity: float = Field(ge=0, lt=1)
    fields: dict[str, str]


@dataclass(frozen=True)
class Group:
    name: str
    fetched_at: datetime
    orbits: list[Orbit]


class CelestrakCollector(Collector):
    name = "celestrak"
    title = "CelesTrak satellite orbits"
    interval = AT_MOST_EVERY

    def __init__(self, db: Database, client: httpx.Client, config: Config) -> None:
        super().__init__(db, client, enabled=config.sources.celestrak)
        self.groups = config.satellites.groups
        self._kept: dict[str, Group] = {}

    def fetch(self, _: str = "") -> dict[str, str]:
        texts: dict[str, str] = {}
        for group in self.groups:
            old = self.db.one("SELECT fetched_at FROM snapshots WHERE name = ?", f"gp:{group}")
            if old and clock.now() - datetime.fromisoformat(old["fetched_at"]) < AT_MOST_EVERY:
                continue  # already had, before something else went wrong
            try:
                got = request(
                    self.client,
                    URL,
                    max_bytes=MAX_BYTES,
                    params={"GROUP": group, "FORMAT": "csv"},
                )
            except SourceError as exc:
                # Keep what did arrive, so it is not asked for again. Never hide `exc`.
                with contextlib.suppress(SourceError):
                    self._save(texts)
                temporary = exc.status is None or exc.status in (500, 503)
                raise SourceError(
                    f"{group}: {exc}",
                    status=exc.status,
                    blocked=not temporary,
                    retry_after=max(exc.retry_after or AFTER_FAILURE, AFTER_FAILURE),
                ) from exc
            texts[group] = got.body.decode("utf-8", errors="replace")
        return texts

    def parse(self, raw: Any) -> dict[str, str]:
        texts: dict[str, str] = raw
        for group, text in texts.items():
            try:
                read_orbits(text)
            except SourceError as exc:
                raise SourceError(f"{group}: {exc}", retry_after=AT_MOST_EVERY) from exc
        return texts

    def store(self, result: Any) -> None:
        self._save(result)

    def _save(self, texts: dict[str, str]) -> None:
        for group, text in texts.items():
            read_orbits(text)
            with self.db.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO snapshots VALUES (?, ?, NULL, NULL, ?)",
                    (f"gp:{group}", clock.iso(clock.now()), text),
                )

    def group(self, name: str) -> Group | None:
        """The newest orbits held for a group, without asking CelesTrak."""
        row = self.db.one("SELECT fetched_at FROM snapshots WHERE name = ?", f"gp:{name}")
        if row is None:
            return None
        fetched = datetime.fromisoformat(row["fetched_at"])
        kept = self._kept.get(name)
        if kept is None or kept.fetched_at != fetched:
            body = self.db.one("SELECT body FROM snapshots WHERE name = ?", f"gp:{name}")
            if body is None:
                return None
            kept = self._kept[name] = Group(name, fetched, read_orbits(body["body"]))
        return kept


def read_orbits(text: str) -> list[Orbit]:
    reader = csv.DictReader(io.StringIO(text))
    if not set(reader.fieldnames or []) >= FIELDS:
        raise SourceError("CelesTrak did not send orbit data")
    orbits: dict[int, Orbit] = {}
    total = 0
    for row in reader:
        total += 1
        try:
            fields = {name: row[name] for name in FIELDS}
            orbit = Orbit.model_validate(
                {
                    "name": row["OBJECT_NAME"],
                    "norad_id": row["NORAD_CAT_ID"],
                    "epoch": row["EPOCH"],
                    "mean_motion": row["MEAN_MOTION"],
                    "eccentricity": row["ECCENTRICITY"],
                    "fields": fields,
                }
            )
        except (ValidationError, ValueError, TypeError, AttributeError):
            continue
        orbits[orbit.norad_id] = orbit
    bad = total - len(orbits)
    if bad:
        log.warning("skipped %d of %d satellites that could not be read", bad, total)
    if not orbits or bad * 4 > total:
        raise SourceError("CelesTrak did not send usable orbit data")
    return list(orbits.values())
