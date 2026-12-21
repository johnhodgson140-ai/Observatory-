"""Open-Meteo: forecast cloud over the big observatories. Free for private, non-commercial use.

Only the observatories' positions are sent, never mine. It is asked only when somebody wants the
ranking, and at most every 3 hours.
"""

import contextlib
import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from engine import clock
from engine.astro.sites import Observatory
from engine.collectors.base import Collector, SourceError, download
from engine.store.db import Database

URL = "https://api.open-meteo.com/v1/forecast"
LINK = "https://open-meteo.com/"
CREDIT = "Weather data by Open-Meteo.com (CC BY 4.0)"
KEEP = timedelta(hours=3)


class Forecast(BaseModel):
    fetched_at: datetime
    cloud: dict[str, dict[str, float]]  # observatory code, then hour, then percent

    def at(self, code: str, hour: datetime) -> float | None:
        return self.cloud.get(code, {}).get(clock.iso(hour))


class OpenMeteoCollector(Collector):
    name = "open_meteo"
    title = "Open-Meteo cloud forecast"

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        sites: list[Observatory],
        *,
        enabled: bool = True,
    ) -> None:
        super().__init__(db, client, enabled=enabled)
        self.sites = sites
        self._asking = threading.Lock()

    def fetch(self, request: str) -> bytes:
        params = {
            "latitude": ",".join(str(s.lat) for s in self.sites),
            "longitude": ",".join(str(s.lon) for s in self.sites),
            "elevation": ",".join(str(s.elevation_m) for s in self.sites),
            "hourly": "cloud_cover",
            "forecast_days": "2",
            "timezone": "GMT",
        }
        try:
            return download(self.client, URL, params=params, max_bytes=2_000_000, max_seconds=15)
        except SourceError as exc:
            if exc.status == 429:  # its limits are for each minute, hour and day
                exc.retry_after = max(exc.retry_after or timedelta(0), timedelta(hours=1))
            raise

    def parse(self, raw: bytes) -> Forecast:
        try:
            places = json.loads(raw)
            if not isinstance(places, list) or len(places) != len(self.sites):
                raise SourceError("Open-Meteo did not send one forecast for each place")
            cloud = {s.code: self._hours(p) for s, p in zip(self.sites, places, strict=True)}
            return Forecast(fetched_at=clock.now(), cloud=cloud)
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            raise SourceError("Open-Meteo sent something that could not be read") from exc

    @staticmethod
    def _hours(place: dict[str, Any]) -> dict[str, float]:
        if place["utc_offset_seconds"] != 0 or place["hourly_units"]["cloud_cover"] != "%":
            raise ValueError("unexpected units")
        out = {}
        hourly = place["hourly"]
        for text, value in zip(hourly["time"], hourly["cloud_cover"], strict=True):
            if value is not None:
                if not 0 <= float(value) <= 100:
                    raise ValueError("impossible cloud")
                hour = datetime.fromisoformat(text).replace(tzinfo=UTC)
                out[clock.iso(hour)] = float(value)
        return out

    def store(self, result: Forecast) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO snapshots VALUES ('open_meteo', ?, NULL, NULL, ?)",
                (clock.iso(result.fetched_at), result.model_dump_json()),
            )

    def kept(self) -> Forecast | None:
        row = self.db.one("SELECT body FROM snapshots WHERE name = 'open_meteo'")
        return Forecast.model_validate_json(row["body"]) if row else None

    def forecast(self) -> Forecast | None:
        """The forecast held, renewed if it is old. Never raises: cloud is only one part."""
        with self._asking:
            kept = self.kept()
            if self.enabled and (kept is None or clock.now() - kept.fetched_at > KEEP):
                # A failure is in the health report. An older forecast still covers 2 days.
                with contextlib.suppress(SourceError):
                    kept = self.collect()
            return kept
