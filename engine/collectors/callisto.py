"""e-CALLISTO: solar radio spectra from stations around the world, and its list of bursts."""

import base64
import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from engine import clock
from engine.collectors.base import Collector, SourceError, request
from engine.config import Config
from engine.radio.spectrum import FileName, Spectrum, draw, read_name, read_spectrum
from engine.store.db import Database

log = logging.getLogger(__name__)
SITE = "https://soleil.i4ds.ch/solarradio/data/"
ARCHIVE = SITE + "2002-20yy_Callisto/"
BURSTS = SITE + "BurstLists/2010-yyyy_Monstein/"
HOME = "https://www.e-callisto.org/"
PAUSE = 0.4  # seconds between two requests
BATCH = 12  # files stored at a time, so the first ones appear quickly
LOOK_BACK = timedelta(hours=24)
TRIES = 3
HORIZON = -1.0  # degrees. Below this the Sun is down at the station
SunAt = Callable[[float, float, datetime], float | None]


def spectrogram_id(name: str) -> str:
    return "spec_" + base64.b32encode(hashlib.sha256(name.encode()).digest()[:15]).decode()


def day_folder(day: date) -> str:
    return f"{ARCHIVE}{day:%Y/%m/%d}/"


def file_url(name: str) -> str:
    return day_folder(read_name(name).start.date()) + name


@dataclass(frozen=True)
class Reading:
    name: str
    body: bytes
    spectrum: Spectrum
    picture: bytes


class CallistoCollector(Collector):
    """New 15-minute files from the chosen receivers. Their night is left out."""

    name = "callisto"
    title = "e-CALLISTO solar radio stations"
    interval = timedelta(minutes=15)

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        config: Config,
        sun_at: SunAt,
        use: Callable[[], None],
    ) -> None:
        super().__init__(db, client, enabled=config.sources.callisto)
        self.streams = config.radio.receivers
        self.sun_at = sun_at
        self.use = use
        self.keep = timedelta(days=config.storage.radio_days)
        self.limit = int(config.storage.radio_max_gb * 1e9)
        self.folder = config.storage.data_dir / "radio"
        self.stop = threading.Event()
        self._behind = True  # yesterday may have files that are not held yet

    # ---- fetching

    def pause_after_success(self) -> timedelta | None:
        return timedelta(seconds=5) if self._behind else self.interval

    def fetch(self, _: str = "") -> tuple[list[tuple[str, bytes]], list[SourceError]]:
        found: list[tuple[str, bytes]] = []
        errors: list[SourceError] = []
        more = False
        for stream in self.streams:
            try:
                names = self._wanted(stream)
            except SourceError as exc:
                errors.append(exc)
                if exc.blocked:
                    break
                continue
            share = max(1, BATCH // len(self.streams))
            more = more or len(names) > share
            for name in names[:share]:
                if self.stop.wait(PAUSE):
                    return found, errors
                try:
                    found.append(
                        (name, request(self.client, file_url(name), max_bytes=5_000_000).body)
                    )
                except SourceError as exc:
                    errors.append(exc)
                    break  # do not keep knocking. The next check tries again
            if any(e.blocked for e in errors):
                break
        self._behind = more or bool(errors)
        return found, errors

    def _wanted(self, stream: str) -> list[str]:
        """Names in the archive that are new, recent and from daytime, newest first."""
        now = clock.now()
        last = self.health().last_success
        days = [now.date()]
        if self._behind or last is None or now - last > timedelta(hours=1) or now.hour < 2:
            days.insert(0, now.date() - timedelta(days=1))
        station = stream[:-3]
        held = {
            r["name"]
            for r in self.db.all("SELECT name FROM spectrograms WHERE started_at >= ?",
                                 clock.iso(now - LOOK_BACK - timedelta(hours=1)))
        } | {
            r["name"]
            for r in self.db.all("SELECT name FROM radio_rejected WHERE tries >= ?", TRIES)
        }  # fmt: skip
        names = []
        for day in days:
            try:
                # The archive's own filter, so its reply is 7 kB and not 900 kB.
                page = request(
                    self.client, day_folder(day), params={"P": f"{station}_*"},
                    max_bytes=3_000_000, max_seconds=60,
                ).body.decode("utf-8", "replace")  # fmt: skip
            except SourceError as exc:
                if exc.status == 404:
                    continue  # this day's folder is made when its first file arrives
                raise
            self.stop.wait(PAUSE)
            for name in set(re.findall(r'href="([\w-]+\.fit\.gz)"', page, re.ASCII)):
                try:
                    parsed = read_name(name)
                except ValueError:
                    continue
                recent = now - LOOK_BACK <= parsed.start <= now + timedelta(minutes=5)
                new = parsed.stream == stream and recent and name not in held
                if new and self._daytime(parsed):
                    names.append(name)
        return sorted(names, reverse=True)

    def place(self, stream: str) -> tuple[float, float] | None:
        """Where a receiver is. Learnt from its own files."""
        row = self.db.one("SELECT body FROM snapshots WHERE name = ?", f"callisto:{stream}")
        if row is None:
            return None
        lat, lon = json.loads(row["body"])
        return lat, lon

    def sun_over(self, stream: str, at: datetime) -> float | None:
        place = self.place(stream)
        return self.sun_at(*place, at) if place else None

    def _daytime(self, name: FileName) -> bool:
        ends = [self.sun_over(name.stream, name.start + timedelta(minutes=m)) for m in (0, 15)]
        return any(altitude is None or altitude > HORIZON for altitude in ends)

    # ---- reading and storing

    def parse(self, raw: Any) -> tuple[list[Reading], list[tuple[str, str]], list[SourceError]]:
        files, errors = raw
        good, bad = [], []
        for name, body in files:
            try:
                spectrum = read_spectrum(name, body)
                good.append(Reading(name, body, spectrum, draw(spectrum)))
            except ValueError as exc:
                log.warning("callisto: could not read %s: %s", name, exc)
                bad.append((name, str(exc)))
        return good, bad, errors

    def store(self, result: Any) -> None:
        good, bad, errors = result
        for reading in good:
            self._save(reading)
        with self.db.transaction() as db:
            for name, reason in bad:
                db.execute(
                    "INSERT INTO radio_rejected VALUES (?, 1, ?, ?) ON CONFLICT (name) DO UPDATE "
                    "SET tries = tries + 1, reason = excluded.reason, at = excluded.at",
                    (name, reason, clock.iso(clock.now())),
                )
        self.tidy()
        self.use()
        if errors:
            # The good files are already safe. Now report what went wrong.
            waits = [e.retry_after for e in errors if e.retry_after]
            raise SourceError(
                "; ".join(dict.fromkeys(str(e) for e in errors)),
                blocked=any(e.blocked for e in errors),
                retry_after=max(waits, default=None),
            )

    def paths(self, ident: str) -> tuple[Path, Path]:
        """The original and its picture. The ID is ours, so no remote name reaches the disk."""
        return self.folder / f"{ident}.fit.gz", self.folder / f"{ident}.png"

    def _save(self, reading: Reading) -> None:
        spectrum, name = reading.spectrum, reading.spectrum.name
        if spectrum.lat is not None and spectrum.lon is not None:
            place = json.dumps([spectrum.lat, spectrum.lon])
            with self.db.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO snapshots VALUES (?, ?, NULL, NULL, ?)",
                    (f"callisto:{name.stream}", clock.iso(clock.now()), place),
                )
        middle = spectrum.started_at + (spectrum.ended_at - spectrum.started_at) / 2
        altitude = self.sun_over(name.stream, middle)
        if altitude is not None and altitude <= HORIZON and not self._daytime(name):
            # Only a receiver's very first files get this far without its position being known.
            with self.db.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO radio_rejected VALUES (?, ?, 'night', ?)",
                    (reading.name, TRIES, clock.iso(clock.now())),
                )
            return
        ident = spectrogram_id(reading.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        for path, body in zip(self.paths(ident), (reading.body, reading.picture), strict=True):
            part = path.with_name(path.name + ".part")
            part.write_bytes(body)
            os.replace(part, path)
        long_enough = spectrum.ended_at - spectrum.started_at >= timedelta(minutes=10)
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO spectrograms VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                (ident, reading.name, name.station, name.receiver,
                 clock.iso(spectrum.started_at), clock.iso(spectrum.ended_at),
                 float(spectrum.mhz[0]), float(spectrum.mhz[-1]), altitude,
                 len(reading.body) + len(reading.picture), clock.iso(clock.now()),
                 "waiting" if long_enough else "too_short"),
            )  # fmt: skip

    def tidy(self) -> None:
        """Pictures with a possible burst are kept until space runs out, the others for a month."""
        rows = self.db.all("SELECT id, started_at, bytes, burst_check FROM spectrograms")
        old = clock.iso(clock.now() - self.keep)
        # First to go: old ones, then the oldest without a burst, then the oldest with one.
        rows.sort(key=lambda r: (r["burst_check"] == "burst", r["started_at"]))
        total = sum(r["bytes"] for r in rows)
        for row in rows:
            expired = row["started_at"] < old and row["burst_check"] != "burst"
            if not expired and total <= self.limit:
                continue
            total -= row["bytes"]
            for path in self.paths(row["id"]):
                path.unlink(missing_ok=True)
            with self.db.transaction() as db:
                db.execute("DELETE FROM spectrograms WHERE id = ?", (row["id"],))


# ---------------------------------------------------------------- the published list


@dataclass(frozen=True)
class Burst:
    """One line of e-CALLISTO's list. Its times are whole minutes."""

    start: datetime
    end: datetime
    kind: str | None  # such as II, III or IV
    intensity: int | None  # 1 to 3
    stations: tuple[str, ...]
    line: str


@dataclass(frozen=True)
class BurstList:
    bursts: tuple[Burst, ...]
    days: frozenset[date]  # days the list says something about, including "no bursts"


ROW = re.compile(r"(\d{8})\s+(##:##|\d\d:\d\d)\+?-(##:##|\d\d:\d\d)\+?(?:\s+(\S+)\s+(.+))?")


def read_bursts(text: str) -> BurstList:
    """Lines it does not understand are skipped, and their day counts as not reported."""
    if not text.lstrip().startswith("Product:"):
        raise SourceError("the burst list has an unexpected layout")
    bursts: list[Burst] = []
    days: set[date] = set()
    unclear: set[date] = set()
    for line in text.splitlines():
        line = line.strip()
        match = ROW.fullmatch(line)
        if not re.match(r"\d{8}\s", line):
            continue
        try:
            day = datetime.strptime(line[:8], "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            continue
        if match and "#" in match[2]:
            days.add(day.date())
            continue
        try:
            if not match or not match[5]:
                raise ValueError("incomplete")
            start, end = (
                datetime.strptime(f"{line[:8]} {t}", "%Y%m%d %H:%M").replace(tzinfo=UTC)
                for t in match.group(2, 3)
            )
        except ValueError:
            log.warning("callisto_bursts: skipped a line: %s", line[:100])
            unclear.add(day.date())
            continue
        if end < start:
            end += timedelta(days=1)
        kind, _, size = match[4].partition("/")
        bursts.append(
            Burst(
                start=start,
                end=end,
                kind=kind if re.fullmatch(r"[A-Z]+", kind) else None,
                intensity=int(size) if size in ("1", "2", "3") else None,
                stations=tuple(s.strip(" ()[]") for s in match[5].split(",") if s.strip(" ()[]")),
                line=line[:500],
            )
        )
        days.add(day.date())
    return BurstList(tuple(bursts), frozenset(days - unclear))


class BurstListCollector(Collector):
    """A month in each file, checked by people. A day appears a day or more afterwards."""

    name = "callisto_bursts"
    title = "e-CALLISTO's published burst list"
    interval = timedelta(hours=12)

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        *,
        enabled: bool,
        use: Callable[[BurstList], None],
    ) -> None:
        super().__init__(db, client, enabled=enabled)
        self.use = use

    @staticmethod
    def url(month: date) -> str:
        return f"{BURSTS}{month:%Y}/e-CALLISTO_{month:%Y_%m}.txt"

    @staticmethod
    def months() -> list[date]:
        this = clock.now().date().replace(day=1)
        return [(this - timedelta(days=1)).replace(day=1), this]

    def fetch(self, _: str = "") -> dict[str, tuple[str, Any]]:
        texts: dict[str, tuple[str, Any]] = {}
        for month in self.months():
            key = f"callisto_bursts:{month:%Y-%m}"
            old = self.db.one("SELECT * FROM snapshots WHERE name = ?", key)
            try:
                got = request(
                    self.client, self.url(month), max_bytes=2_000_000,
                    etag=old["etag"] if old else None,
                    last_modified=old["last_modified"] if old else None,
                )  # fmt: skip
            except SourceError as exc:
                if exc.status == 404:
                    continue  # a new month has no list for its first days
                raise
            texts[key] = (
                (got.body.decode("utf-8", "replace"), got)
                if got.changed or old is None
                else (old["body"], None)
            )
        return texts

    def parse(self, raw: Any) -> tuple[BurstList, Any]:
        lists = [read_bursts(text) for text, _ in raw.values()]
        return merge(lists), raw

    def store(self, result: Any) -> None:
        found, raw = result
        self.use(found)
        with self.db.transaction() as db:
            for key, (text, got) in raw.items():
                if got:
                    db.execute(
                        "INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?)",
                        (key, clock.iso(clock.now()), got.etag, got.last_modified, text),
                    )

    def kept(self) -> BurstList:
        lists = []
        for month in self.months():
            key = f"callisto_bursts:{month:%Y-%m}"
            row = self.db.one("SELECT body FROM snapshots WHERE name = ?", key)
            if row:
                lists.append(read_bursts(row["body"]))
        return merge(lists)


def merge(lists: Sequence[BurstList]) -> BurstList:
    return BurstList(
        tuple(b for found in lists for b in found.bursts),
        frozenset(d for found in lists for d in found.days),
    )
