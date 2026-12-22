"""NASA's Solar Dynamics Observatory: the latest pictures of the Sun."""

import hashlib
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from engine import clock
from engine.collectors.base import Collector, SourceError, request
from engine.config import Config
from engine.store.db import Database

log = logging.getLogger(__name__)
URL = "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_{size}_{name}.jpg"
CREDIT = "Courtesy of NASA/SDO and the AIA, EVE, and HMI science teams."
MAX_BYTES = 12_000_000
TITLES = {
    "0094": "Flaring regions, 94 ångström",
    "0131": "Flares, 131 ångström",
    "0171": "Quiet corona and loops, 171 ångström",
    "0193": "Hot corona and coronal holes, 193 ångström",
    "0211": "Active regions, 211 ångström",
    "0304": "Chromosphere and prominences, 304 ångström",
    "0335": "Active regions, 335 ångström",
    "1600": "Upper photosphere, 1600 ångström",
    "1700": "Photosphere, 1700 ångström",
    "hmib": "Magnetic field",
    "hmibc": "Magnetic field, coloured",
    "hmii": "Visible surface",
    "hmiic": "Visible surface, coloured",
    "hmiif": "Visible surface, evened out",
    "hmid": "Surface movement",
}


@dataclass(frozen=True)
class Image:
    wavelength: str
    path: Path
    sha256: str
    published_at: datetime | None
    fetched_at: datetime


@dataclass(frozen=True)
class Download:
    wavelength: str
    body: bytes
    etag: str | None
    last_modified: str | None


def http_time(text: str | None) -> datetime | None:
    try:
        return parsedate_to_datetime(text) if text else None
    except ValueError:
        return None


class SunImageCollector(Collector):
    name = "nasa_sdo"
    title = "NASA SDO pictures of the Sun"
    interval = timedelta(minutes=15)

    def __init__(self, db: Database, client: httpx.Client, config: Config) -> None:
        super().__init__(db, client, enabled=config.sources.sdo)
        self.wavelengths = config.sun.wavelengths
        self.size = config.sun.image_size
        self.keep = timedelta(days=config.storage.image_days)
        self.limit = int(config.storage.max_gb * 1e9)
        self.folder = config.storage.data_dir / "images" / "sun"

    def fetch(self, _: str = "") -> tuple[list[Download], list[SourceError]]:
        new, errors = [], []
        for wavelength in self.wavelengths:
            old = self._newest_row(wavelength)
            # NASA writes the HMI names in capitals.
            url = URL.format(size=self.size, name=wavelength.upper())
            try:
                got = request(
                    self.client,
                    url,
                    max_bytes=MAX_BYTES,
                    etag=old["etag"] if old else None,
                    last_modified=old["last_modified"] if old else None,
                )
            except SourceError as exc:
                errors.append(SourceError(f"{wavelength}: {exc}", blocked=exc.blocked,
                                          retry_after=exc.retry_after))  # fmt: skip
                if exc.blocked:
                    break
                continue
            if got.changed:
                new.append(Download(wavelength, got.body, got.etag, got.last_modified))
        return new, errors

    def parse(self, raw: Any) -> tuple[list[Download], list[SourceError]]:
        new, errors = raw
        good = []
        for image in new:
            body = image.body.rstrip(b"\0\r\n")
            if body.startswith(b"\xff\xd8\xff") and body.endswith(b"\xff\xd9"):
                good.append(image)
            else:
                errors.append(SourceError(f"{image.wavelength}: not a complete picture"))
        return good, errors

    def store(self, result: Any) -> None:
        images, errors = result
        for image in images:
            self._save(image)
        self.tidy()
        if errors:
            # The good pictures are already safe. Now report what went wrong.
            waits = [e.retry_after for e in errors if e.retry_after]
            raise SourceError(
                "; ".join(str(e) for e in errors),
                blocked=any(e.blocked for e in errors),
                retry_after=max(waits, default=None),
            )

    def _save(self, image: Download) -> None:
        digest = hashlib.sha256(image.body).hexdigest()
        old = self._newest_row(image.wavelength)
        if old and old["sha256"] == digest:
            return  # the same picture again is not news
        now = clock.now()
        # Built only from our own names and clock, never from anything downloaded.
        name = f"{image.wavelength}/{now:%Y%m%dT%H%M%SZ}_{digest[:8]}.jpg"
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(image.body)
        os.replace(part, path)
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO sun_images (wavelength, file, sha256, bytes, etag, last_modified, "
                "fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (image.wavelength, name, digest, len(image.body), image.etag,
                 image.last_modified, clock.iso(now)),
            )  # fmt: skip

    def tidy(self) -> None:
        """Every picture for a week, then the first of each day, and never over the limit."""
        rows = self.db.all("SELECT * FROM sun_images ORDER BY fetched_at, id")
        newest = {r["wavelength"]: r["id"] for r in rows}
        old = clock.iso(clock.now() - self.keep)
        days: set[tuple[str, str]] = set()
        kept = []
        for row in rows:
            day = (row["wavelength"], row["fetched_at"][:10])
            extra = row["fetched_at"] < old and day in days
            days.add(day)
            if extra and newest[row["wavelength"]] != row["id"]:
                self._delete(row)
            else:
                kept.append(row)
        total = sum(r["bytes"] for r in kept)
        for row in kept:
            if total <= self.limit:
                break
            if newest[row["wavelength"]] != row["id"]:
                self._delete(row)
                total -= row["bytes"]

    def _delete(self, row: Any) -> None:
        (self.folder / row["file"]).unlink(missing_ok=True)
        with self.db.transaction() as db:
            db.execute("DELETE FROM sun_images WHERE id = ?", (row["id"],))

    def _newest_row(self, wavelength: str) -> Any:
        row = self.db.one(
            "SELECT * FROM sun_images WHERE wavelength = ? ORDER BY fetched_at DESC, id DESC",
            wavelength,
        )
        # If somebody deleted the file, fetch it again instead of trusting the record.
        return row if row and (self.folder / row["file"]).exists() else None

    def newest(self, wavelength: str) -> Image | None:
        row = self._newest_row(wavelength)
        return self._image(row) if row else None

    def newest_between(self, wavelength: str, since: datetime, until: datetime) -> Image | None:
        """The last one fetched in a time range, if it is still kept."""
        row = self.db.one(
            "SELECT * FROM sun_images WHERE wavelength = ? AND fetched_at >= ? AND fetched_at < ? "
            "ORDER BY fetched_at DESC LIMIT 1",
            wavelength, clock.iso(since), clock.iso(until),
        )  # fmt: skip
        return self._image(row) if row and (self.folder / row["file"]).exists() else None

    def _image(self, row: Any) -> Image:
        return Image(
            wavelength=row["wavelength"],
            path=self.folder / row["file"],
            sha256=row["sha256"],
            published_at=http_time(row["last_modified"]),
            fetched_at=datetime.fromisoformat(row["fetched_at"]),
        )
