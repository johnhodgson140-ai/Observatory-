"""Joins the parts together: one Engine object that the routes ask questions of."""

import logging
import threading
import time
from concurrent.futures import Future
from datetime import datetime, timedelta

import httpx

from engine import __version__, clock
from engine.api import models as m
from engine.astro import tonight
from engine.astro.catalogue import Catalogue, SkyObject
from engine.astro.sky import SUN_WARNING, Report, Sky
from engine.collectors.base import USER_AGENT, Collector, SourceError
from engine.collectors.ephemeris import EphemerisCollector
from engine.collectors.simbad import SimbadCollector
from engine.config import Config
from engine.errors import ApiError, location_not_set
from engine.store.db import Database

log = logging.getLogger(__name__)
STAGE = 1
TONIGHT_KEEP = timedelta(minutes=5)
CALCULATED = "Engine calculation using NASA JPL DE440s"
CALCULATED_URL = "https://ssd.jpl.nasa.gov/planets/eph_export.html"
PHASES = [
    "New Moon", "Waxing crescent", "First quarter", "Waxing gibbous",
    "Full Moon", "Waning gibbous", "Last quarter", "Waning crescent",
]  # fmt: skip


def calculated(simbad: bool = False) -> m.Meta:
    return m.Meta(
        generated_at=clock.now(),
        source=f"{CALCULATED}, object from SIMBAD (CDS)" if simbad else CALCULATED,
        source_url="https://simbad.cds.unistra.fr/" if simbad else CALCULATED_URL,
        source_time=None,
        stale=False,
    )


class Engine:
    def __init__(self, config: Config, client: httpx.Client | None = None) -> None:
        self.config = config
        self.started_at = clock.now()
        folder = config.storage.data_dir
        self.db = Database(folder / "engine.sqlite3")
        self.client = client or httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(12, connect=6)
        )
        self.catalogue = Catalogue()
        self.ephemeris = EphemerisCollector(self.db, self.client, folder)
        self.simbad = SimbadCollector(self.db, self.client, enabled=config.sources.simbad)
        self.collectors: list[Collector] = [self.ephemeris, self.simbad]
        self._sky: Sky | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tonight: tuple[datetime, Future[m.TonightData]] | None = None
        self._tonight_lock = threading.Lock()

    # ---- background work

    def start(self) -> None:
        self._thread = threading.Thread(target=self._prepare, name="prepare", daemon=True)
        self._thread.start()

    def _prepare(self) -> None:
        """Get the JPL file, trying again with longer and longer waits."""
        while not self._stop.is_set():
            try:
                self.load_sky()
                return
            except SourceError as exc:
                health = self.ephemeris.health()
                if health.status == "blocked":
                    return
                log.warning("planet positions are not ready: %s", exc)
                due = health.next_check or clock.now() + timedelta(minutes=1)
                self._stop.wait(max((due - clock.now()).total_seconds(), 1))

    def load_sky(self) -> None:
        path = self.ephemeris.collect()
        if self.config.location.is_set:
            self._sky = Sky(path, self.config)

    def close(self) -> None:
        self._stop.set()
        self.client.close()
        if self._thread:
            self._thread.join(timeout=5)
        self.db.close()

    @property
    def sky(self) -> Sky:
        if not self.config.location.is_set:
            raise location_not_set()
        if self._sky is None:
            raise ApiError(
                503,
                "not_ready",
                "The planet position file (31 MB) is still being fetched. "
                "Try again in a minute, or see /health.",
            )
        return self._sky

    # ---- answers

    def health(self) -> m.HealthData:
        reports = [m.SourceHealth(**vars(c.health())) for c in self.collectors]
        bad = any(r.status in ("error", "blocked") for r in reports)
        return m.HealthData(
            version=__version__,
            stage=STAGE,
            status="degraded" if bad else "ok",
            location_set=self.config.location.is_set,
            started_at=self.started_at,
            sources=reports,
        )

    def search(self, query: str, limit: int) -> m.SearchData:
        return m.SearchData(
            query=query,
            results=[
                m.SearchResult(
                    name=obj.name,
                    matched=label,
                    type=obj.type,
                    designations=list(obj.designations),
                    constellation=obj.constellation,
                    magnitude=obj.magnitude,
                )
                for obj, label in self.catalogue.search(query, limit)
            ],
        )

    def find(self, name: str) -> SkyObject:
        found = self.catalogue.find(name)
        if found:
            return found
        suggestions = self.catalogue.suggest(name)
        try:
            entry = self.simbad.lookup(name)
        except SourceError as exc:
            if not self.simbad.enabled:
                raise ApiError(
                    404,
                    "object_not_found",
                    f"No object called '{name}' in the built-in list. Online lookup is off.",
                    suggestions,
                ) from exc
            if not any(c.isdigit() for c in name) and self.catalogue.suggest(name, 0.85):
                # Almost certainly a typing mistake, so do not blame the online lookup.
                raise ApiError(
                    404, "object_not_found", f"No object called '{name}'.", suggestions
                ) from exc
            raise ApiError(
                503,
                "lookup_unavailable",
                f"'{name}' is not in the built-in list, and the online name lookup (SIMBAD) "
                "is not available right now.",
                suggestions,
            ) from exc
        if entry is None:
            message = f"No object called '{name}'."
            raise ApiError(404, "object_not_found", message, suggestions)
        return SkyObject(
            name=entry.main_id.removeprefix("NAME "),
            type=entry.otype_txt or "unknown",
            magnitude=entry.magnitude,
            magnitude_band="V" if entry.magnitude is not None else None,
            ra=entry.ra,
            dec=entry.dec,
            pm_ra=entry.pmra or 0.0,
            pm_dec=entry.pmdec or 0.0,
            origin="simbad",
        )

    def object(self, name: str) -> m.ObjectData:
        sky = self.sky
        obj = self.find(name)
        return describe(obj, sky.report(obj), sky)

    def tonight(self) -> m.TonightData:
        """Worked out at most once every few minutes, however many people ask."""
        sky = self.sky
        with self._tonight_lock:
            kept = self._tonight
            fresh = kept is not None and clock.now() - kept[0] < TONIGHT_KEEP
            if kept and fresh:
                future, mine = kept[1], False
            else:
                future, mine = Future(), True
                self._tonight = (clock.now(), future)
        if mine:
            started = time.monotonic()
            try:
                future.set_result(plan_tonight(sky, self.catalogue, clock.now()))
            except BaseException as exc:
                self._tonight = None
                future.set_exception(exc)
            log.info("tonight worked out in %.1f s", time.monotonic() - started)
        return future.result()


def describe(obj: SkyObject, r: Report, sky: Sky) -> m.ObjectData:
    warnings = []
    if r.near_sun:
        warnings.append(m.Warning_(code="near_sun", message=SUN_WARNING))
    highest = None
    if r.next_highest and r.highest_altitude is not None:
        highest = m.Highest(time=r.next_highest, altitude=round(r.highest_altitude, 3))
    band = obj.magnitude_band
    if obj.body is not None:
        band = "V" if r.magnitude is not None else None
    return m.ObjectData(
        name=obj.name,
        type=obj.type,
        designations=list(obj.designations),
        aliases=list(obj.aliases),
        constellation=obj.constellation or sky.constellation(r.position),
        origin="simbad" if obj.origin == "simbad" else "built-in",
        time=r.at,
        ra=round(r.position.ra, 5) % 360,
        dec=round(r.position.dec, 5),
        altitude=round(r.position.altitude, 3),
        azimuth=round(r.position.azimuth, 3) % 360,
        distance_au=r.position.distance_au,
        above_horizon=r.above_horizon,
        dark_enough=r.dark_enough,
        observable_now=r.above_horizon and r.dark_enough and not r.near_sun,
        visibility=r.pattern,  # type: ignore[arg-type]
        next_rise=r.next_rise,
        next_highest=highest,
        next_set=r.next_set,
        sun_altitude=round(r.sun_altitude, 3),
        sun_separation=round(r.sun_separation, 2),
        moon_separation=None if r.moon_separation is None else round(r.moon_separation, 2),
        moon_illumination=round(r.moon_illumination, 3),
        magnitude=r.magnitude,
        magnitude_band=band,
        size_arcmin=obj.size_arcmin,
        warnings=warnings,
    )


def plan_tonight(sky: Sky, catalogue: Catalogue, at: datetime) -> m.TonightData:
    dark = tonight.darkness(sky, at)
    moon = catalogue.find("Moon")
    if moon is None:
        raise RuntimeError("the built-in list has no Moon")
    note = None
    picks: list[tonight.Pick] = []
    middle = at
    if dark.dark_from and dark.dark_until:
        start = max(dark.dark_from, at)
        middle = start + (dark.dark_until - start) / 2
        picks = tonight.best_objects(sky, catalogue, start, dark.dark_until)
    else:
        note = (
            f"The Sun does not get {-sky.settings.dark_sun_altitude:g} degrees below the horizon "
            "tonight, so it never gets dark enough. You can change this limit in config.toml."
        )
    objects = []
    for p in picks:
        place = sky.position(p.object, p.best_time)
        objects.append(
            m.TonightObject(
                name=p.object.name,
                type=p.object.type,
                designations=list(p.object.designations),
                constellation=p.object.constellation or sky.constellation(place),
                ra=round(place.ra, 5) % 360,
                dec=round(place.dec, 5),
                score=p.score,
                reason=p.reason,
                best_time=p.best_time,
                best_altitude=round(p.best_altitude, 1),
                best_azimuth=round(p.best_azimuth, 1) % 360,
                magnitude=p.magnitude,
                moon_separation=None if p.moon_separation is None else round(p.moon_separation, 1),
            )
        )
    angle = sky.moon_phase_angle(middle)
    return m.TonightData(
        darkness=m.DarknessData(
            **dark.times,
            dark_from=dark.dark_from,
            dark_until=dark.dark_until,
            dark_sun_altitude=sky.settings.dark_sun_altitude,
        ),
        moon=m.MoonData(
            illumination=round(sky.illumination(middle), 3),
            phase=PHASES[int((angle + 22.5) // 45) % 8],
            next_rise=sky.next_rise(moon, at),
            next_set=sky.next_set(moon, at),
        ),
        objects=objects,
        note=note,
    )
