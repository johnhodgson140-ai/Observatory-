"""Joins the parts together: one Engine object that the routes ask questions of."""

import json
import logging
import threading
import time
from concurrent.futures import Future
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from skyfield.api import load, load_file

from engine import __version__, clock
from engine.api import models as m
from engine.astro import tonight
from engine.astro.catalogue import Catalogue, SkyObject
from engine.astro.satellites import Point, Satellites, is_low, is_stale
from engine.astro.sites import judge, load_sites, look
from engine.astro.sky import SUN_WARNING, Report, Sky, sun_height, target_of
from engine.collectors.archives import EsoCollector, Found, MastCollector, Searches
from engine.collectors.base import USER_AGENT, Collector, SourceError
from engine.collectors.callisto import BurstList, BurstListCollector, CallistoCollector, file_url
from engine.collectors.celestrak import CelestrakCollector, Group, Orbit
from engine.collectors.ephemeris import EphemerisCollector
from engine.collectors.flaresense import FlareSense
from engine.collectors.gcn import GcnCollector
from engine.collectors.jpl import ApproachCollector, FireballCollector
from engine.collectors.noaa import (
    AlertCollector,
    FlareCollector,
    KpCollector,
    XrayCollector,
    XrayRow,
)
from engine.collectors.open_meteo import CREDIT as CLOUD_CREDIT
from engine.collectors.open_meteo import LINK as CLOUD_LINK
from engine.collectors.open_meteo import OpenMeteoCollector
from engine.collectors.sdo import CREDIT, TITLES, Image, SunImageCollector
from engine.collectors.simbad import SimbadCollector
from engine.config import Config
from engine.errors import ApiError, location_not_set
from engine.events import cosmic, radio, solar_system
from engine.events import space_weather as weather
from engine.events.log import EventLog, event_id
from engine.images.facts import TERMS, known_telescope
from engine.images.photos import PhotoFolder
from engine.jarvis.codex import Codex
from engine.jarvis.jarvis import Jarvis
from engine.keys import Keys
from engine.reports import Reports
from engine.store.db import Database

log = logging.getLogger(__name__)
STAGE = 7
# Older than this is reported as stale. NASA's pictures normally change several times an hour,
# X-ray values every minute, and Kp values soon after each 3-hour period ends.
IMAGE_STALE = timedelta(hours=2)
XRAY_STALE = timedelta(minutes=20)
KP_STALE = timedelta(hours=4)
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


def not_ready() -> ApiError:
    return ApiError(
        503,
        "not_ready",
        "The planet position file (31 MB) is still being fetched. "
        "Try again in a minute, or see /health.",
    )


def pass_point(p: Point) -> m.PassPoint:
    return m.PassPoint(
        time=p.time, altitude=round(p.altitude, 1), azimuth=round(p.azimuth, 1) % 360
    )


def newest_xray(rows: list[XrayRow]) -> XrayRow | None:
    good = [r for r in rows if r.energy == "0.1-0.8nm" and r.flux > 0]
    return max(good, key=lambda r: r.time_tag, default=None)


class Engine:
    def __init__(
        self, config: Config, client: httpx.Client | None = None, keys: Keys | None = None
    ) -> None:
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
        self._sky: Sky | None = None
        self._satellites: Satellites | None = None
        self.events = EventLog(self.db, config)
        self.observer = weather.Observer(
            config.location.latitude, config.location.longitude, self._sun_altitude
        )
        noaa = config.sources.noaa
        self.sun_images = SunImageCollector(self.db, self.client, config)
        self.flares = FlareCollector(self.db, self.client, enabled=noaa, use=self._use_flares)
        self.xray = XrayCollector(self.db, self.client, enabled=noaa)
        self.kp = KpCollector(self.db, self.client, enabled=noaa, use=self._use_kp)
        self.alerts = AlertCollector(self.db, self.client, enabled=noaa, use=self._use_alerts)
        self.celestrak = CelestrakCollector(self.db, self.client, config)
        self.fireballs = FireballCollector(self.db, self.client, config, self._use_fireballs)
        self.asteroids = ApproachCollector(self.db, self.client, config, self._use_approaches)
        self.gcn = GcnCollector(self.db, self.client, config, keys or Keys(), self._use_notice)
        self.cloud = OpenMeteoCollector(
            self.db, self.client, load_sites(), enabled=config.sources.open_meteo
        )
        callisto = config.sources.callisto
        self.radio = CallistoCollector(
            self.db, self.client, config, self._sun_over, self._use_spectra
        )
        self.burst_list = BurstListCollector(
            self.db, self.client, enabled=callisto, use=self._use_burst_list
        )
        self.detector = FlareSense(
            self.db, self.client, config, lambda i: self.radio.paths(i)[0], self._use_verdicts
        )
        self.photos = PhotoFolder(self.db, self.client, config, self.catalogue)
        self.mast = MastCollector(self.db, self.client, config, enabled=config.sources.mast)
        self.eso = EsoCollector(self.db, self.client, config, enabled=config.sources.eso)
        self.searches = Searches([self.mast, self.eso])
        self.collectors: list[Collector] = [
            self.ephemeris,
            self.simbad,
            self.sun_images,
            self.flares,
            self.xray,
            self.kp,
            self.alerts,
            self.celestrak,
            self.fireballs,
            self.asteroids,
            self.gcn,
            self.cloud,
            self.radio,
            self.burst_list,
            self.detector,
            self.photos,
            self.mast,
            self.eso,
        ]
        ask = config.jarvis
        self.codex = Codex(folder / "jarvis", ask.program, ask.model, ask.effort)
        self.jarvis = Jarvis(
            self, self.codex, ask.model, enabled=ask.enabled, second_check=ask.second_check,
            seconds=ask.max_seconds,
        )  # fmt: skip
        self.reports = Reports(self)
        self._radio_events = threading.Lock()  # two sources feed the same bursts
        self._storms = threading.Lock()  # two sources feed the same storms
        self._prepared = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._tonight: tuple[datetime, Future[m.TonightData]] | None = None
        self._tonight_lock = threading.Lock()

    # ---- background work

    def start(self) -> None:
        """One thread for each source, so a slow or broken one cannot hold up the others."""
        jobs = [threading.Thread(target=self._prepare, name="prepare", daemon=True)]
        for source in self.collectors:
            if source.enabled and source.interval:
                jobs.append(
                    threading.Thread(
                        target=self._repeat, args=(source,), name=source.name, daemon=True
                    )
                )
        jobs.append(
            threading.Thread(target=self.gcn.run, args=(self._stop,), name="gcn", daemon=True)
        )
        self.searches.start()
        self.reports.start()
        self._threads = jobs
        for job in jobs:
            job.start()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _repeat(self, source: Collector) -> None:
        # Give the planet file a moment, because scoring asks whether the Sun was up.
        self._prepared.wait(timeout=30)
        while not self._stop.is_set():
            wait = 60.0
            try:
                health = source.health()
                if health.status != "blocked":
                    # Kept in the database, so restarting never means asking too often.
                    due = health.next_check
                    if due is None or due <= clock.now():
                        source.collect()
                        due = source.health().next_check
                    if due:
                        wait = (due - clock.now()).total_seconds()
            except SourceError:
                pass  # already logged and in the health report
            except Exception:
                log.exception("%s: the scheduler had a problem and carries on", source.name)
            self._stop.wait(min(max(wait, 1), 60))

    def _prepare(self) -> None:
        """Get the JPL file, trying again with longer and longer waits."""
        while not self._stop.is_set():
            try:
                self.load_sky()
                self._prepared.set()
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
        self._satellites = Satellites(load.timescale(builtin=True), load_file(str(path)))
        if self.config.location.is_set:
            self._sky = Sky(path, self.config)

    def close(self) -> None:
        self._stop.set()
        self.jarvis.stop.set()
        self.codex.close()
        self.reports.close()
        for source in (self.radio, self.photos, self.mast, self.eso):
            source.stop.set()
        self._prepared.set()
        self.client.close()
        for job in self._threads:
            job.join(timeout=5)
        self.db.close()

    @property
    def sky(self) -> Sky:
        if not self.config.location.is_set:
            raise location_not_set()
        if self._sky is None:
            raise not_ready()
        return self._sky

    # ---- turning data into events

    def _sun_altitude(self, at: datetime) -> float | None:
        if self._sky is None:
            return None
        return float(self._sky.sun_altitude(self._sky.ts.from_datetime(at)))

    def _use_flares(self, rows: list[Any]) -> None:
        weather.record_flares(self.events, rows, self.observer)

    def _use_kp(self, rows: list[Any]) -> None:
        with self._storms:
            weather.save_kp(self.db, "kp", {r.time_tag: r.Kp for r in rows})
            weather.record_storms(self.db, self.events, self.observer)

    def _use_alerts(self, rows: list[Any]) -> None:
        messages = []
        for row in rows:
            try:
                message = weather.read_message(row.message)
            except ValueError as exc:
                log.warning("skipped a NOAA message (%s): %s", row.product_id, exc)
                continue
            if message:
                messages.append(message)
        with self._storms:
            weather.record_messages(self.db, self.events, messages, self.observer)

    def _use_fireballs(self, rows: list[Any]) -> None:
        solar_system.record_fireballs(self.events, rows, self.observer)

    def _use_approaches(self, rows: list[Any]) -> None:
        closest = self.config.alerts.maximum_asteroid_distance
        solar_system.record_approaches(self.events, rows, closest)

    def _sun_over(self, lat: float, lon: float, at: datetime) -> float | None:
        """Height of the Sun above any place on Earth, in degrees."""
        if self._satellites is None:
            return None
        return sun_height(self._satellites.eph, self._satellites.ts, lat, lon, at)

    def _use_spectra(self) -> None:
        self.detector.check_new(self.radio.stop)

    def _use_verdicts(self, idents: list[str]) -> None:
        rows = [self.db.one("SELECT * FROM spectrograms WHERE id = ?", i) for i in idents]
        found = [r for r in rows if r and r["burst_check"] == "burst"]
        with self._radio_events:
            radio.record_detections(self.events, found, self.burst_list.kept())

    def _use_burst_list(self, published: BurstList) -> None:
        with self._radio_events:
            radio.record_list(self.events, published)

    def _use_notice(self, notice: cosmic.Notice) -> str:
        return cosmic.record_notice(self.db, self.events, notice)

    # ---- answers

    def sun(self) -> tuple[m.SunData, datetime | None]:
        """What is held about the Sun, and the time of the newest measurement."""
        now = clock.now()
        images = []
        for wavelength in self.sun_images.wavelengths:
            image = self.sun_images.newest(wavelength)
            if image:
                images.append(
                    m.SunImage(
                        wavelength=wavelength,
                        title=TITLES[wavelength],
                        image_url=f"/api/v1/sun/image/{wavelength}",
                        image_time=None,
                        published_at=image.published_at,
                        fetched_at=image.fetched_at,
                        stale=now - (image.published_at or image.fetched_at) > IMAGE_STALE,
                        credit=CREDIT,
                    )
                )
        flares = []
        for f in reversed(self.flares.kept()):
            if f.max_class and now - f.begin_time <= timedelta(days=7):
                ident = event_id(weather.NOAA, f"flare:{clock.iso(f.begin_time)}")
                flares.append(
                    m.FlareBrief(
                        flare_class=f.max_class,
                        started_at=f.begin_time,
                        peak_at=f.max_time,
                        ended_at=f.end_time,
                        event_id=ident if self.events.get(ident) else None,
                    )
                )
        xray = None
        row = newest_xray(self.xray.kept())
        if row:
            xray = m.Xray(
                level=row.flux,
                flare_class=weather.flare_class(row.flux),
                observed_at=row.time_tag,
                stale=now - row.time_tag > XRAY_STALE,
            )
        kp = None
        periods = self.kp.kept()
        if periods:
            last = max(periods, key=lambda r: r.time_tag)
            end = last.time_tag + weather.INTERVAL
            kp = m.Kp(
                value=last.Kp,
                period_start=last.time_tag,
                period_end=end,
                g_scale=weather.storm_level(last.Kp) or None,
                stale=now - end > KP_STALE,
            )
        if not images and not xray and not kp and not flares:
            raise ApiError(
                503,
                "source_unavailable",
                "There is no Sun data yet. NASA and NOAA may still be loading or may be down. "
                "See /health.",
            )
        return m.SunData(images=images, flares=flares, xray=xray, kp=kp), (
            xray.observed_at if xray else None
        )

    def sun_image(self, wavelength: str) -> Image:
        wavelength = wavelength.lower()
        if wavelength not in self.sun_images.wavelengths:
            raise ApiError(
                404,
                "image_not_found",
                "That picture is not collected. Wavelengths are chosen in config.toml.",
                self.sun_images.wavelengths,
            )
        image = self.sun_images.newest(wavelength)
        if image is None:
            raise ApiError(503, "source_unavailable", "No picture has arrived from NASA yet.")
        return image

    # ---- satellites

    def satellite_group(self, name: str) -> Group:
        if name not in self.celestrak.groups:
            raise ApiError(
                404,
                "group_not_found",
                f"The group '{name}' is not collected. Groups are chosen in config.toml.",
                self.celestrak.groups,
            )
        group = self.celestrak.group(name)
        if group is None:
            message = "No satellite orbits have arrived from CelesTrak yet. See /health."
            raise ApiError(503, "source_unavailable", message)
        return group

    def orbit(self, norad_id: int) -> Orbit:
        held = [g for g in map(self.celestrak.group, self.celestrak.groups) if g]
        if not held:
            message = "No satellite orbits have arrived from CelesTrak yet. See /health."
            raise ApiError(503, "source_unavailable", message)
        matches = [o for g in held for o in g.orbits if o.norad_id == norad_id]
        if not matches:
            raise ApiError(
                404, "satellite_not_found", f"No satellite {norad_id} in the collected groups."
            )
        return max(matches, key=lambda o: o.epoch)

    @property
    def tracker(self) -> Satellites:
        if self._satellites is None:
            raise not_ready()
        return self._satellites

    def satellites(self, name: str) -> tuple[m.SatellitesData, datetime | None]:
        group = self.satellite_group(name)
        at = clock.now()
        found = []
        for orbit in group.orbits:
            for place in self.tracker.places(orbit, [at]):
                found.append(
                    m.SatelliteNow(
                        norad_id=orbit.norad_id,
                        name=orbit.name,
                        lat=round(place.lat, 4),
                        lon=round(place.lon, 4),
                        altitude_km=round(place.altitude_km, 1),
                        speed_km_s=round(place.speed_km_s, 3),
                        sunlit=place.sunlit,
                        orbit_epoch=orbit.epoch,
                        orbit_age_hours=round((at - orbit.epoch).total_seconds() / 3600, 1),
                        orbit_stale=is_stale(orbit, at),
                    )
                )
        newest = max((o.epoch for o in group.orbits), default=None)
        return m.SatellitesData(group=name, time=at, satellites=found), newest

    def track(self, norad_id: int, minutes: int) -> m.TrackData:
        orbit = self.orbit(norad_id)
        at = clock.now()
        step = 30 if minutes <= 180 else 60
        times = [at + timedelta(seconds=s) for s in range(0, minutes * 60 + 1, step)]
        return m.TrackData(
            norad_id=norad_id,
            name=orbit.name,
            orbit_epoch=orbit.epoch,
            orbit_stale=is_stale(orbit, at),
            points=[
                m.TrackPoint(
                    time=p.time,
                    lat=round(p.lat, 4),
                    lon=round(p.lon, 4),
                    altitude_km=round(p.altitude_km, 1),
                    sunlit=p.sunlit,
                )
                for p in self.tracker.places(orbit, times)
            ],
        )

    def passes(self, norad_id: int, days: int) -> m.PassesData:
        place = self.config.location
        if place.latitude is None or place.longitude is None:
            raise location_not_set()
        orbit = self.orbit(norad_id)
        settings = self.config.satellites
        since = clock.now()
        until = since + timedelta(days=days)
        found = self.tracker.passes(
            orbit,
            (place.latitude, place.longitude, place.elevation_m),
            since,
            until,
            settings.minimum_altitude,
            settings.dark_sun_altitude,
        )
        return m.PassesData(
            norad_id=norad_id,
            name=orbit.name,
            orbit_epoch=orbit.epoch,
            orbit_stale=is_stale(orbit, since),
            since=since,
            until=until,
            passes=[
                m.SatellitePass(
                    start=pass_point(p.start),
                    highest=pass_point(p.highest),
                    end=pass_point(p.end),
                    enters_shadow=p.enters_shadow,
                    leaves_shadow=p.leaves_shadow,
                )
                for p in found
            ],
            note=None if is_low(orbit) else "orbit_too_high",
        )

    # ---- asteroids and observatories

    def approaches(self, days: int) -> m.ApproachesData:
        held = self.asteroids.kept()
        if held is None:
            message = "No asteroid list has arrived from NASA JPL yet. See /health."
            raise ApiError(503, "source_unavailable", message)
        _, rows = held
        since = clock.now()
        until = since + timedelta(days=days)
        known = solar_system.known_approaches(self.events)
        return m.ApproachesData(
            since=since,
            until=until,
            approaches=[
                m.Approach(
                    designation=r.designation,
                    name=r.name,
                    closest_at=r.closest_at,
                    time_uncertainty_minutes=r.time_uncertainty_minutes,
                    distance_km=round(r.distance_km),
                    distance_min_km=round(r.distance_min_km),
                    distance_max_km=round(r.distance_max_km),
                    distance_lunar=round(r.distance_lunar, 2),
                    speed_km_s=round(r.speed_km_s, 2),
                    diameter_min_m=r.diameter_min_m,
                    diameter_max_m=r.diameter_max_m,
                    size_source=r.size_source,
                    event_id=solar_system.approach_event(
                        self.events, solar_system.approach_key(r, known)
                    ),
                )
                for r in rows
                if since <= r.closest_at <= until
            ],
            note="A close approach is not an impact risk.",
        )

    def best_sites(self, name: str) -> m.SitesData:
        tracker = self.tracker  # says so if the planet file is not here yet
        obj = self.find(name)
        now = clock.now()
        hour = (now + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        forecast = self.cloud.forecast()
        is_sun = obj.body == 10
        views = []
        for site, altitude, sun in look(
            self.cloud.sites, tracker.ts, tracker.eph, target_of(tracker.eph, obj), now
        ):
            altitude = round(altitude, 1)  # so the number shown always matches the verdict
            cloud = forecast.at(site.code, hour) if forecast else None
            views.append(judge(site, obj.name, altitude, sun, cloud, is_sun=is_sun))
        views.sort(key=lambda v: (-v.score, -v.altitude))
        cloudy = forecast is not None and any(v.cloud is not None for v in views)
        return m.SitesData(
            object=obj.name,
            time=now,
            sites=[
                m.Site(
                    name=v.site.name,
                    place=m.EarthPlace(lat=v.site.lat, lon=v.site.lon, place=v.site.place),
                    elevation_m=v.site.elevation_m,
                    possible=v.possible,
                    score=v.score,
                    reasons=v.reasons,
                    object_altitude=v.altitude,
                    dark=v.sun_altitude <= -12,
                    cloud_percent=v.cloud,
                    cloud_forecast_for=hour if v.cloud is not None else None,
                    source_url="https://ssd.jpl.nasa.gov/horizons/",
                )
                for v in views
            ],
            cloud_fetched_at=forecast.fetched_at if forecast and cloudy else None,
            cloud_credit=CLOUD_CREDIT if cloudy else None,
            cloud_credit_url=CLOUD_LINK if cloudy else None,
            warnings=[m.Warning_(code="near_sun", message=SUN_WARNING)] if is_sun else [],
            note="Places with a good view, worked out from the sky and the weather. "
            "This engine cannot control or book any telescope.",
        )

    # ---- solar radio

    def spectrograms(
        self, station: str | None, since: datetime | None, limit: int
    ) -> m.SpectrogramsData:
        now = clock.now()
        since = since or now - timedelta(hours=24)
        streams = self.radio.streams
        if station:
            wanted = station.casefold()
            streams = [s for s in streams if wanted in (s.casefold(), s[:-3].casefold())]
            if not streams:
                raise ApiError(
                    404,
                    "station_not_found",
                    f"The station '{station}' is not collected. Stations are chosen in "
                    "config.toml.",
                    self.radio.streams,
                )
        marks = ", ".join("?" * len(streams))
        chosen = f"station || '_' || receiver IN ({marks})"
        rows = self.db.all(
            f"SELECT * FROM spectrograms WHERE {chosen} AND started_at >= ? "  # noqa: S608
            "ORDER BY started_at DESC, station LIMIT ?",
            *streams, clock.iso(since), limit,
        )  # fmt: skip
        if not rows and not self.radio.enabled:
            raise ApiError(503, "source_unavailable", "Solar radio is turned off in config.toml.")
        if not rows and self.radio.health().last_success is None:
            message = "No solar radio data has arrived from e-CALLISTO yet. See /health."
            raise ApiError(503, "source_unavailable", message)
        return m.SpectrogramsData(
            since=since,
            spectrograms=[self._spectrogram(r) for r in rows],
            receivers=[self._receiver(s, now) for s in streams],
            burst_threshold=self.detector.threshold,
            note="A station only sees the Sun in its own daytime. A high score means a possible "
            "burst, not a certain one, and some bursts are missed.",
        )

    def _spectrogram(self, row: Any) -> m.Spectrogram:
        check = row["burst_check"]
        ident = None
        if check == "burst":
            ident = radio.event_of(row["started_at"])
        return m.Spectrogram(
            id=row["id"],
            station=row["station"],
            receiver=row["receiver"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            frequency_min_mhz=round(row["frequency_min"], 1),
            frequency_max_mhz=round(row["frequency_max"], 1),
            image_url=f"/api/v1/radio/spectrograms/{row['id']}/image",
            source_url=file_url(row["name"]),
            sun_altitude=None if row["sun_altitude"] is None else round(row["sun_altitude"], 1),
            burst_check="off" if check == "waiting" and not self.detector.on else check,
            burst_score=row["score"],
            event_ids=[ident] if ident and self.events.get(ident) else [],
        )

    def _receiver(self, stream: str, now: datetime) -> m.RadioReceiver:
        place = self.radio.place(stream)
        height = self.radio.sun_over(stream, now)
        newest = self.db.one(
            "SELECT max(ended_at) AS t FROM spectrograms WHERE station = ? AND receiver = ?",
            stream[:-3], stream[-2:],
        )  # fmt: skip
        return m.RadioReceiver(
            station=stream[:-3],
            receiver=stream[-2:],
            place=m.EarthPlace(lat=place[0], lon=place[1], place=None) if place else None,
            sun_altitude=None if height is None else round(height, 1),
            newest_at=newest["t"] if newest else None,
        )

    def spectrogram_image(self, ident: str) -> Path:
        # Only an ID found in the database is ever turned into a path.
        row = self.db.one("SELECT id FROM spectrograms WHERE id = ?", ident)
        path = self.radio.paths(row["id"])[1] if row else None
        if path is None or not path.exists():
            raise ApiError(404, "image_not_found", f"There is no spectrogram '{ident}'.")
        return path

    # ---- archives and my own photos

    def archive_images(self, name: str) -> m.ArchiveData:
        """Whatever is held now. Missing searches start in the background."""
        obj = self.find(name)
        images = [
            self._own_image(p) for p in self.photos.all() if p["object"] == obj.name
        ]  # fmt: skip
        searches = []
        for archive in self.searches.archives:
            status, message = self.searches.state(archive, obj)
            searches.append(
                m.ArchiveSearch(
                    archive=archive.name,
                    title=archive.title,
                    status=status,
                    searched_at=archive.searched(obj.name),
                    message=message,
                )
            )
            rows = self.db.all(
                "SELECT * FROM archive_images WHERE object = ? AND source = ? ORDER BY place",
                obj.name, archive.name,
            )  # fmt: skip
            images += [self._archive_image(r) for r in rows]
        return m.ArchiveData(
            object=obj.name,
            images=images,
            searches=searches,
            note="These are past observations, not live pictures. Each has its date.",
        )

    @staticmethod
    def _archive_image(row: Any) -> m.ArchiveImage:
        found = Found(**json.loads(row["details"]))
        ident = row["id"]
        return m.ArchiveImage(
            id=ident,
            origin="archive",
            object=row["object"],
            title=found.title,
            taken_at=clock.parse(found.taken_at),
            taken_until=clock.parse(found.taken_until),
            telescope=found.telescope,
            instrument=found.instrument,
            filters=found.filters,
            exposure_seconds=found.exposure_seconds,
            colour=found.colour,
            credit=found.credit,
            licence=found.licence,
            preview_url=f"/api/v1/archive/images/{ident}/preview" if row["preview_bytes"] else None,
            source_url=found.source_url,
            file_url=found.file_url,
        )

    @staticmethod
    def _photo(photo: dict[str, Any]) -> m.Photo:
        known = known_telescope(photo["telescope"])
        credit, licence = TERMS[known] if known else ("My own photo", None)
        return m.Photo(
            **photo,
            credit=credit,
            licence=licence,
            preview_url=f"/api/v1/archive/images/{photo['id']}/preview",
        )

    def _own_image(self, photo: dict[str, Any]) -> m.ArchiveImage:
        mine = self._photo(photo)
        return m.ArchiveImage(
            origin="mine",
            title=f"My photo of {mine.object}",
            taken_until=None,
            colour=None,
            source_url=None,
            file_url=None,
            **{
                k: getattr(mine, k)
                for k in (
                    "id", "object", "taken_at", "telescope", "instrument", "filters",
                    "exposure_seconds", "credit", "licence", "preview_url",
                )
            },
        )  # fmt: skip

    def my_photos(self, untagged: bool) -> m.PhotosData:
        photos = [self._photo(p) for p in self.photos.all()]
        return m.PhotosData(
            photos=[p for p in photos if not (untagged and p.object)],
            unreadable=[m.PhotoProblem(file=f, problem=p) for f, p in self.photos.problems()],
        )

    def tag_photo(self, ident: str, tag: m.PhotoTag) -> m.Photo:
        name = self.find(tag.object).name if tag.object else None
        if not self.photos.tag(ident, name, tag.telescope):
            raise ApiError(404, "photo_not_found", f"There is no photo '{ident}'.")
        return next(self._photo(p) for p in self.photos.all() if p["id"] == ident)

    def image_preview(self, ident: str) -> Path:
        # Only an ID found in the database is ever turned into a path.
        path = None
        if self.db.one("SELECT 1 FROM photo_files WHERE photo_id = ?", ident):
            path = self.photos.preview(ident)
        elif row := self.db.one("SELECT source FROM archive_images WHERE id = ?", ident):
            path = {a.name: a for a in self.searches.archives}[row["source"]].path(ident)
        if path is None or not path.exists():
            raise ApiError(404, "image_not_found", f"There is no picture '{ident}'.")
        return path

    def events_stale(self) -> bool:
        sources = (
            self.flares, self.kp, self.alerts, self.fireballs, self.asteroids, self.gcn,
            self.burst_list,
        )  # fmt: skip
        return any(c.is_late() for c in sources)

    def source_health(self) -> list[m.SourceHealth]:
        return [m.SourceHealth(**vars(c.health())) for c in self.collectors]

    def health(self) -> m.HealthData:
        reports = self.source_health()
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
