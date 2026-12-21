"""NOAA Space Weather Prediction Center: flares, X-ray level, Kp index and alerts."""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar, TypeVar

import httpx
from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field, ValidationError

from engine import clock
from engine.collectors.base import Collector, Fetched, SourceError, request
from engine.store.db import Database

log = logging.getLogger(__name__)
SITE = "https://services.swpc.noaa.gov"
MAX_BYTES = 3_000_000
Row = TypeVar("Row", bound=BaseModel)


def _utc(value: Any) -> Any:
    """NOAA writes some times without a zone. They are all UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _maybe(value: Any) -> Any:
    """An unknown time is sent as null, or as text such as 'Unk'."""
    return None if value in (None, "", "Unk") else _utc(value)


Utc = Annotated[AwareDatetime, BeforeValidator(_utc)]
MaybeUtc = Annotated[AwareDatetime | None, BeforeValidator(_maybe)]


class Flare(BaseModel):
    begin_time: Utc
    max_time: MaybeUtc = None
    end_time: MaybeUtc = None
    max_class: str | None = Field(None, max_length=10)
    satellite: int


class XrayRow(BaseModel):
    time_tag: Utc
    flux: float
    energy: str


class KpRow(BaseModel):
    time_tag: Utc
    Kp: float = Field(ge=0, le=9)


class AlertRow(BaseModel):
    product_id: str
    message: str = Field(max_length=20_000)


def read_rows(text: str, model: type[Row]) -> list[Row]:
    """Checked rows. A few bad ones are skipped, but a mostly bad reply is refused."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise SourceError("NOAA sent something that is not JSON") from exc
    if not isinstance(raw, list):
        raise SourceError("NOAA changed the shape of this data")
    rows = []
    for item in raw:
        try:
            rows.append(model.model_validate(item))
        except ValidationError:
            continue
    bad = len(raw) - len(rows)
    if bad:
        log.warning("skipped %d of %d rows that could not be read", bad, len(raw))
    if bad * 4 > len(raw):
        raise SourceError("NOAA changed the shape of this data")
    return rows


class NoaaCollector(Collector):
    """Reads one or more NOAA files and hands the checked rows to `use`."""

    interval = timedelta(minutes=5)
    paths: ClassVar[dict[str, str]]
    model: ClassVar[type[BaseModel]]
    may_be_empty: ClassVar[bool] = False

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        *,
        enabled: bool = True,
        use: Callable[[list[Any]], None] | None = None,
    ) -> None:
        super().__init__(db, client, enabled=enabled)
        self.use = use
        self._fetched: dict[str, Fetched] = {}

    def fetch(self, _: str = "") -> dict[str, str]:
        texts = {}
        self._fetched = {}
        for name, path in self.paths.items():
            old = self.db.one("SELECT * FROM snapshots WHERE name = ?", name)
            got = request(
                self.client,
                SITE + path,
                max_bytes=MAX_BYTES,
                etag=old["etag"] if old else None,
                last_modified=old["last_modified"] if old else None,
            )
            self._fetched[name] = got
            texts[name] = old["body"] if old and not got.changed else got.body.decode("utf-8")
        return texts

    def parse(self, raw: Any) -> list[Any]:
        rows: list[Any] = []
        for name, text in raw.items():
            found = read_rows(text, self.model)
            if not found and not self.may_be_empty:
                raise SourceError(f"NOAA sent an empty list for {name}")
            rows += found
        return rows

    def store(self, result: Any) -> None:
        if self.use:
            self.use(result)
        # Remember the reply last. If anything above failed, the next check gets it all again.
        with self.db.transaction() as db:
            for name, got in self._fetched.items():
                if got.changed:
                    db.execute(
                        "INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?)",
                        (name, clock.iso(clock.now()), got.etag, got.last_modified,
                         got.body.decode("utf-8")),
                    )  # fmt: skip

    def kept(self) -> list[Any]:
        """The newest rows held, without asking NOAA."""
        rows: list[Any] = []
        for name in self.paths:
            old = self.db.one("SELECT body FROM snapshots WHERE name = ?", name)
            if old:
                rows += read_rows(old["body"], self.model)
        return rows


class FlareCollector(NoaaCollector):
    """The 7-day list fills any gap from when the engine was off. The other file is quickest."""

    name = "noaa_flares"
    title = "NOAA solar flares"
    model = Flare
    may_be_empty = True
    paths: ClassVar[dict[str, str]] = {
        "flares_week": "/json/goes/primary/xray-flares-7-day.json",
        "flares_latest": "/json/goes/primary/xray-flares-latest.json",
    }

    def parse(self, raw: Any) -> list[Flare]:
        return merge_flares(super().parse(raw))

    def kept(self) -> list[Flare]:
        return merge_flares(super().kept())


def merge_flares(flares: list[Flare]) -> list[Flare]:
    """One entry per flare, oldest first. Later entries in the input win."""
    unique = {flare.begin_time: flare for flare in flares}
    return [unique[begin] for begin in sorted(unique)]


class XrayCollector(NoaaCollector):
    name = "noaa_xray"
    title = "NOAA X-ray level"
    model = XrayRow
    paths: ClassVar[dict[str, str]] = {"xray": "/json/goes/primary/xrays-6-hour.json"}


class KpCollector(NoaaCollector):
    name = "noaa_kp"
    title = "NOAA Kp index"
    interval = timedelta(minutes=15)
    model = KpRow
    paths: ClassVar[dict[str, str]] = {"kp": "/products/noaa-planetary-k-index.json"}


class AlertCollector(NoaaCollector):
    name = "noaa_alerts"
    title = "NOAA alerts, watches and warnings"
    model = AlertRow
    may_be_empty = True
    paths: ClassVar[dict[str, str]] = {"alerts": "/products/alerts.json"}
