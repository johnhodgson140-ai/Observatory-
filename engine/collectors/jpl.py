"""Fireballs and asteroid close approaches from NASA JPL's CNEOS.

JPL's fair use policy asks for one request at a time, no repeated requests for the same data, and
a User-Agent with contact information. The contact is only sent if I put one in config.toml.
"""

import json
import logging
import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal, TypeVar

import httpx
from pydantic import BaseModel, Field, ValidationError
from skyfield.api import load

from engine import clock
from engine.collectors.base import USER_AGENT, Collector, SourceError, request
from engine.config import Config
from engine.store.db import Database

log = logging.getLogger(__name__)
SITE = "https://ssd-api.jpl.nasa.gov/"
MAX_BYTES = 5_000_000
AU_KM = 149_597_870.7
LUNAR_KM = 384_400.0  # the average distance JPL calls "1 LD"
FIREBALL_HISTORY = timedelta(days=365)
AHEAD_DAYS = 60
T = TypeVar("T")
_one_at_a_time = threading.Lock()


def read_table(body: bytes, version: str) -> list[dict[str, Any]]:
    """JPL sends a list of field names, then one list of values for each record."""
    try:
        reply = json.loads(body)
        found = str(reply["signature"]["version"])
        if found.split(".")[0] != version.split(".")[0]:
            raise SourceError(f"JPL changed its data format to version {found}")
        if int(reply["count"]) == 0:
            return []
        fields, rows = reply["fields"], reply["data"]
        table = [dict(zip(fields, row, strict=True)) for row in rows]
        if len(table) != int(reply["count"]):
            raise SourceError("JPL's reply is not complete")
    except (ValueError, KeyError, TypeError) as exc:
        raise SourceError("JPL sent something that could not be read") from exc
    return table


def read_rows(table: list[dict[str, Any]], read: Callable[[dict[str, Any]], T]) -> list[T]:
    good = []
    for row in table:
        try:
            good.append(read(row))
        except (ValidationError, ValueError, KeyError, TypeError) as exc:
            log.warning("skipped a JPL record that could not be read: %s", type(exc).__name__)
    if (len(table) - len(good)) * 4 > len(table):
        raise SourceError("too many of JPL's records could not be read")
    return good


class JplCollector(Collector):
    path: ClassVar[str]
    version: ClassVar[str]

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        config: Config,
        use: Callable[[list[Any]], None],
    ) -> None:
        super().__init__(db, client, enabled=config.sources.jpl)
        self.use = use
        contact = config.sources.contact
        self.user_agent = f"{USER_AGENT} {contact}" if contact else USER_AGENT

    def ask(self, params: dict[str, str]) -> bytes:
        with _one_at_a_time:
            return request(
                self.client,
                SITE + self.path,
                params=params,
                max_bytes=MAX_BYTES,
                headers={"User-Agent": self.user_agent},
            ).body


# ---------------------------------------------------------------- fireballs


class Fireball(BaseModel):
    at: datetime
    energy_kt: float = Field(ge=0)
    radiated_joules: float = Field(ge=0)
    lat: float | None = Field(ge=-90, le=90)
    lon: float | None = Field(ge=-180, le=180)
    altitude_km: float | None
    speed_km_s: float | None
    original: dict[str, Any]


def signed(value: str | None, direction: str | None, plus: str, minus: str) -> float | None:
    """'173.1' and 'W' become -173.1. Without a clear direction there is no position at all."""
    if value is None or direction not in (plus, minus):
        return None
    number = float(value)
    if number < 0:
        raise ValueError("a negative number together with a direction")
    return number if direction == plus else -number


def read_fireball(row: dict[str, Any]) -> Fireball:
    lat = signed(row["lat"], row["lat-dir"], "N", "S")
    lon = signed(row["lon"], row["lon-dir"], "E", "W")
    known = lat is not None and lon is not None
    vx, vy, vz = (row.get(name) for name in ("vx", "vy", "vz"))
    speed = None
    if vx is not None and vy is not None and vz is not None:
        speed = round(math.hypot(float(vx), float(vy), float(vz)), 1)
    return Fireball(
        at=datetime.strptime(row["date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC),
        energy_kt=row["impact-e"],
        radiated_joules=float(row["energy"]) * 1e10,
        lat=lat if known else None,
        lon=lon if known else None,
        altitude_km=row["alt"],
        speed_km_s=speed,
        original=row,
    )


class FireballCollector(JplCollector):
    name = "jpl_fireballs"
    title = "NASA JPL fireballs"
    interval = timedelta(days=1)  # a few are added each month
    path = "fireball.api"
    version = "1.2"

    def fetch(self, request: str) -> bytes:
        since = clock.now() - FIREBALL_HISTORY
        return self.ask({"date-min": f"{since:%Y-%m-%d}", "vel-comp": "true"})

    def parse(self, raw: bytes) -> list[Fireball]:
        rows = read_rows(read_table(raw, self.version), read_fireball)
        return sorted(rows, key=lambda r: r.at)

    def store(self, result: list[Fireball]) -> None:
        self.use(result)


# ---------------------------------------------------------------- asteroids


@dataclass(frozen=True)
class CloseApproach:
    identity: str  # stays the same when an asteroid is given a number or a name
    designation: str
    name: str | None
    label: str
    closest_at: datetime
    time_uncertainty_minutes: float | None
    distance_km: float
    distance_min_km: float
    distance_max_km: float
    speed_km_s: float
    absolute_magnitude: float | None
    diameter_min_m: float | None
    diameter_max_m: float | None
    size_source: Literal["measured", "estimated"] | None
    original: dict[str, Any]

    @property
    def distance_lunar(self) -> float:
        return self.distance_km / LUNAR_KM


def read_uncertainty(text: str | None) -> float | None:
    """'< 00:01', '02:23' or '5_15:51' (days, hours, minutes) in minutes."""
    found = re.fullmatch(r"<?\s*(?:(\d+)_)?(\d+):(\d+)", (text or "").strip())
    if not found:
        return None
    days, hours, minutes = (int(v or 0) for v in found.groups())
    return days * 1440 + hours * 60 + minutes


def two_figures(value: float) -> float:
    return float(f"{value:.1e}")


def read_size(
    diameter: str | None, sigma: str | None, brightness: float | None
) -> tuple[float | None, float | None, Literal["measured", "estimated"] | None]:
    """Metres. An estimate assumes 5% to 25% of sunlight is reflected, as CNEOS does."""
    if diameter is not None:
        middle, spread = float(diameter) * 1000, float(sigma or 0) * 1000
        return max(middle - spread, 0), middle + spread, "measured"
    if brightness is None:
        return None, None, None
    base = 1_329_000 * 10 ** (-brightness / 5)
    return two_figures(base / 0.25**0.5), two_figures(base / 0.05**0.5), "estimated"


def read_approach(row: dict[str, Any], ts: Any) -> CloseApproach:
    full = " ".join(str(row["fullname"]).split())
    provisional = re.search(r"\(([^()]+)\)$", full)
    identity = provisional.group(1) if provisional else str(row["des"])
    named = re.fullmatch(r"\d+ ([^()\d][^()]*?)(?: \([^()]+\))?", full)
    brightness = float(row["h"]) if row["h"] is not None else None
    small, large, source = read_size(row["diameter"], row["diameter_sigma"], brightness)
    distances = [float(row[name]) * AU_KM for name in ("dist", "dist_min", "dist_max")]
    if not all(math.isfinite(d) and d >= 0 for d in distances):
        raise ValueError("impossible distance")
    return CloseApproach(
        identity=identity,
        designation=str(row["des"]),
        name=named.group(1) if named else None,
        label=identity if full == f"({identity})" else full,
        # JPL gives TDB, which is over a minute ahead of UTC.
        closest_at=ts.tdb_jd(float(row["jd"])).utc_datetime(),
        time_uncertainty_minutes=read_uncertainty(row["t_sigma_f"]),
        distance_km=distances[0],
        distance_min_km=distances[1],
        distance_max_km=distances[2],
        speed_km_s=float(row["v_rel"]),
        absolute_magnitude=brightness,
        diameter_min_m=small,
        diameter_max_m=large,
        size_source=source,
        original=row,
    )


class ApproachCollector(JplCollector):
    name = "jpl_approaches"
    title = "NASA JPL asteroid close approaches"
    interval = timedelta(hours=12)  # new asteroids are found most days
    path = "cad.api"
    version = "1.5"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.ts = load.timescale(builtin=True)
        self._raw = b""
        self._kept: tuple[str, list[CloseApproach]] | None = None

    def fetch(self, request: str) -> bytes:
        now = clock.now()
        return self.ask(
            {
                "date-min": f"{now - timedelta(days=2):%Y-%m-%d}",
                "date-max": f"{now + timedelta(days=AHEAD_DAYS + 1):%Y-%m-%d}",
                "dist-max": "0.05",
                "diameter": "true",
                "fullname": "true",
            }
        )

    def parse(self, raw: bytes) -> list[CloseApproach]:
        self._raw = raw
        rows = read_rows(read_table(raw, self.version), lambda r: read_approach(r, self.ts))
        return sorted(rows, key=lambda r: r.closest_at)

    def store(self, result: list[CloseApproach]) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO snapshots VALUES (?, ?, NULL, NULL, ?)",
                ("jpl_approaches", clock.iso(clock.now()), self._raw.decode()),
            )
        self.use(result)

    def kept(self) -> tuple[datetime, list[CloseApproach]] | None:
        """The newest list held and when it arrived, without asking JPL."""
        row = self.db.one("SELECT * FROM snapshots WHERE name = 'jpl_approaches'")
        if row is None:
            return None
        if self._kept is None or self._kept[0] != row["fetched_at"]:
            table = read_table(row["body"].encode(), self.version)
            rows = read_rows(table, lambda r: read_approach(r, self.ts))
            self._kept = (row["fetched_at"], sorted(rows, key=lambda r: r.closest_at))
        return datetime.fromisoformat(self._kept[0]), self._kept[1]
