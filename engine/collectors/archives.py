"""Public Hubble, Webb and European Southern Observatory images of one object, on request."""

import hashlib
import json
import logging
import math
import os
import queue
import re
import threading
from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Literal

import httpx

from engine import clock
from engine.astro.catalogue import SkyObject
from engine.collectors.base import Collector, SourceError, request, retry_after
from engine.config import Config
from engine.images.preview import open_picture, read_fits, shrink
from engine.store.db import Database

log = logging.getLogger(__name__)
FRESH = timedelta(days=30)  # old observations do not change, and new ones are rare
WAIT = 90  # seconds for one question to MAST
PAUSE = 0.5  # seconds between two previews
MOST_ROWS = 5000
MJD = datetime(1858, 11, 17, tzinfo=UTC)


@dataclass(frozen=True)
class Found:
    """One archive image worth showing."""

    key: str  # the archive's own name for it
    title: str
    taken_at: str | None
    taken_until: str | None
    telescope: str
    instrument: str
    filters: str | None
    exposure_seconds: float | None
    colour: bool
    credit: str
    licence: str
    source_url: str
    file_url: str | None
    preview: dict[str, str] | None  # how to ask for a preview


def plain(value: Any) -> str | None:
    """Astropy tables have their own kinds of nothing."""
    text = " ".join(str(value).split())
    return None if text in ("", "--", "nan", "None", "N/A") else text[:300]


def number(value: Any) -> float | None:
    if plain(value) is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if abs(out) < 1e300 else None


def impatient(session: Any) -> None:
    """Astroquery waits for ever unless it is told not to."""
    ask = session.request

    def request(*args: Any, **options: Any) -> Any:
        return ask(*args, **{**options, "timeout": (15, WAIT)})

    session.request = request


def mjd(value: Any) -> str | None:
    """Archives count days from 1858."""
    days = number(value)
    if days is None or not 30_000 < days < 100_000:
        return None
    return clock.iso(MJD + timedelta(days=days))


class ArchiveCollector(Collector):
    interval = None
    name: ClassVar[Literal["mast", "eso"]]
    folder_name = "archive_previews"

    def __init__(
        self, db: Database, client: httpx.Client, config: Config, *, enabled: bool
    ) -> None:
        super().__init__(db, client, enabled=enabled)
        self.folder = config.storage.data_dir / self.folder_name
        self.limit = int(config.storage.archive_max_gb * 1e9)
        self.stop = threading.Event()

    # ---- what each archive does differently

    @abstractmethod
    def search(self, name: str, ra: float | None, dec: float | None) -> Iterable[Any]:
        """Ask Astroquery. Raises whatever it raises."""

    @abstractmethod
    def choose(self, rows: Iterable[Any], name: str) -> list[Found]:
        """The best few, with some variety."""

    @abstractmethod
    def picture(self, found: Found) -> bytes:
        """A small JPEG. Raises ValueError or SourceError."""

    def covers(self, obj: SkyObject) -> bool:
        """Whether this archive can be asked about such an object at all."""
        return obj.ra is not None

    # ---- the same for all

    def fetch(self, asked: str) -> Any:
        what = json.loads(asked)
        try:
            rows = self.search(what["name"], what["ra"], what["dec"])
        except Exception as exc:
            raise self._explain(exc) from exc
        if self.stop.is_set():
            raise SourceError("the engine is stopping")
        chosen = self.choose(rows, what["name"])
        pictures: dict[str, bytes] = {}
        refused = None
        for found in chosen:
            if not found.preview:
                continue
            if self.stop.wait(PAUSE):
                break
            try:
                pictures[found.key] = self.picture(found)
            except ValueError as exc:
                log.info("%s: no preview for %s: %s", self.name, found.key, exc)
            except SourceError as exc:
                log.info("%s: no preview for %s: %s", self.name, found.key, exc)
                refused = exc
                break  # do not keep knocking
        return what["name"], chosen, pictures, refused

    def _explain(self, exc: Exception) -> SourceError:
        """Astroquery raises errors from several other packages."""
        reply = getattr(exc, "response", None)
        status = getattr(reply, "status_code", None) or getattr(exc, "code", None)
        if isinstance(status, int) and 400 <= status < 600:
            header = reply.headers.get("Retry-After") if reply is not None else None
            return SourceError(
                f"{self.title} replied {status}",
                status=status,
                blocked=status == 403,
                retry_after=retry_after(header, clock.now()),
            )
        if "timeout" in type(exc).__name__.lower() or "timed out" in str(exc):
            return SourceError(f"{self.title} took too long to answer")
        return SourceError(f"{self.title} could not be searched ({type(exc).__name__})")

    def parse(self, raw: Any) -> Any:
        return raw

    def store(self, result: Any) -> None:
        name, chosen, pictures, refused = result
        self.folder.mkdir(parents=True, exist_ok=True)
        old = self.db.all(
            "SELECT id FROM archive_images WHERE object = ? AND source = ?", name, self.name
        )
        sizes = {}
        for found in chosen:
            if body := pictures.get(found.key):
                path = self.path(self.row_id(name, found))
                part = path.with_suffix(".part")
                part.write_bytes(body)
                os.replace(part, path)
                sizes[found.key] = len(body)
        with self.db.transaction() as db:
            db.execute(
                "DELETE FROM archive_images WHERE object = ? AND source = ?", (name, self.name)
            )
            for place, found in enumerate(chosen):
                db.execute(
                    "INSERT OR REPLACE INTO archive_images VALUES (?, ?, ?, ?, ?, ?)",
                    (self.row_id(name, found), name, self.name, place,
                     json.dumps(asdict(found)), sizes.get(found.key, 0)),
                )  # fmt: skip
            if refused is None:
                db.execute(
                    "INSERT OR REPLACE INTO archive_searches VALUES (?, ?, ?, ?)",
                    (name, self.name, clock.iso(clock.now()), len(chosen)),
                )
        kept = {self.row_id(name, found) for found in chosen if found.key in sizes}
        for row in old:
            if row["id"] not in kept:
                self.path(row["id"]).unlink(missing_ok=True)
        self.tidy(keep=name)
        if refused:
            raise refused  # what was found is safe. The next search gets the missing previews

    @staticmethod
    def row_id(name: str, found: Found) -> str:
        """The same image can be found for two objects, such as a galaxy and its nucleus."""
        return "img_" + hashlib.sha256(f"{name}\n{found.key}".encode()).hexdigest()[:24]

    def path(self, ident: str) -> Path:
        return self.folder / f"{ident}.jpg"

    def tidy(self, keep: str) -> None:
        """Over the limit, the objects searched for longest ago lose their previews first."""
        rows = self.db.all(
            "SELECT i.id, i.object, i.preview_bytes AS size, coalesce(s.searched_at, '') AS at "
            "FROM archive_images i LEFT JOIN archive_searches s USING (object, source) "
            "WHERE i.preview_bytes > 0 ORDER BY at"
        )
        total = sum(r["size"] for r in rows)
        for row in rows:
            if total <= self.limit:
                return
            if row["object"] == keep:
                continue
            total -= row["size"]
            self.path(row["id"]).unlink(missing_ok=True)
            with self.db.transaction() as db:
                db.execute("UPDATE archive_images SET preview_bytes = 0 WHERE id = ?", (row["id"],))

    def searched(self, name: str) -> datetime | None:
        row = self.db.one(
            "SELECT searched_at FROM archive_searches WHERE object = ? AND source = ?",
            name, self.name,
        )  # fmt: skip
        return clock.parse(row["searched_at"]) if row else None


# ---------------------------------------------------------------- Hubble and Webb

HUBBLE, WEBB = "Hubble Space Telescope", "James Webb Space Telescope"
CAMERAS = {
    "ACS/WFC", "ACS/HRC", "WFC3/UVIS", "WFC3/IR", "WFPC2/PC", "WFPC2/WFC", "WFPC2",
    "NIRCAM/IMAGE", "MIRI/IMAGE", "NIRISS/IMAGE",
}  # fmt: skip
PLANETS = {"Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune", "Pluto"}


class MastCollector(ArchiveCollector):
    name = "mast"
    title = "Hubble and Webb archive (MAST)"

    def covers(self, obj: SkyObject) -> bool:
        return obj.ra is not None or obj.name in PLANETS

    def search(self, name: str, ra: float | None, dec: float | None) -> Iterable[Any]:
        # Astroquery takes seconds to load, so only when it is needed.
        from astroquery.mast import ObservationsClass

        service = ObservationsClass()
        service._portal_api_connection.TIMEOUT = WAIT
        impatient(service._portal_api_connection._session)

        def pictures(**where: Any) -> list[dict[str, Any]]:
            found = service.query_criteria(
                dataproduct_type="image", intentType="science", dataRights="PUBLIC",
                calib_level=[3], pagesize=MOST_ROWS, page=1, **where,
            )  # fmt: skip
            return [{**dict(r), "ra": ra, "dec": dec} for r in found]

        if ra is None or dec is None:
            names = [f"{name.upper()}*", f"{name}*"]
            return pictures(target_name=names, obs_collection=["HST", "JWST"])
        # Asking for pictures by position can take MAST many minutes. Its lists of observations
        # are quick, so find the projects that looked here, then ask for their pictures.
        rows = []
        if hubble := self._projects("hst", ra, dec):
            # "detection" is one picture made from all of a visit's filters, often in colour.
            rows += pictures(proposal_id=hubble, obs_collection="HST", filters="detection")
        if self.stop.is_set():
            return []
        if webb := self._projects("jwst", ra, dec):
            rows += pictures(
                proposal_id=webb,
                obs_collection="JWST",
                instrument_name=["NIRCAM/IMAGE", "MIRI/IMAGE", "NIRISS/IMAGE"],
            )
        return rows

    @staticmethod
    def _projects(mission: str, ra: float, dec: float) -> list[str]:
        """The projects that spent longest taking pictures around a place."""
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astroquery.mast import MastMissionsClass

        service = MastMissionsClass(mission=mission)
        service._service_api_connection.TIMEOUT = WAIT
        impatient(service._service_api_connection._session)
        rows = service.query_region(
            SkyCoord(ra, dec, unit="deg"), radius=2 * u.arcmin, limit=MOST_ROWS
        )
        return projects(mission, rows)

    def choose(self, rows: Iterable[Any], name: str) -> list[Found]:
        best: dict[tuple[str, ...], tuple[float, Found]] = {}
        for row in rows:
            exact = self._shows(row, name)
            url = plain(row["jpegURL"]) or ""
            camera, key = plain(row["instrument_name"]), plain(row["obs_id"])
            proposal = plain(row["proposal_id"])
            if not (exact and key and proposal and camera in CAMERAS):
                continue
            if not re.fullmatch(r"\d{1,6}", proposal, re.ASCII):
                continue
            if row["dataRights"] != "PUBLIC" or not re.fullmatch(
                r"mast:(HST|JWST)/product/[\w.-]+\.jpg", url, re.ASCII
            ):
                continue
            hubble = row["obs_collection"] == "HST"
            colour = url.endswith("_color.jpg")
            seconds = number(row["t_exptime"])
            data = plain(row["dataURL"]) or ""
            telescope = HUBBLE if hubble else WEBB
            leader = plain(row["proposal_pi"])
            mission = "hst" if hubble else "jwst"
            found = Found(
                key=f"mast:{key}",
                title=plain(row["obs_title"]) or f"{name}, {telescope}",
                taken_at=mjd(row["t_min"]),
                taken_until=mjd(row["t_max"]),
                telescope=telescope,
                instrument=camera,
                # The archive calls a picture made from all filters "detection".
                filters=None if plain(row["filters"]) == "detection" else plain(row["filters"]),
                exposure_seconds=None if seconds is None else round(seconds, 1),
                colour=colour,
                credit=("NASA, ESA, STScI" if hubble else "NASA, ESA, CSA, STScI")
                + (f"; {leader} (proposal {proposal})" if leader else ""),
                licence="Public domain (CC0)",
                source_url="https://archive.stsci.edu/proposal_search.php"
                f"?mission={mission}&id={proposal}",
                file_url=f"https://mast.stsci.edu/api/v0.1/Download/file?uri={data}"
                if re.fullmatch(r"mast:(HST|JWST)/product/[\w.-]+", data, re.ASCII)
                else None,
                preview={"uri": url},
            )
            # One picture for each camera, project and kind: a project often has hundreds.
            group = (telescope, camera, proposal, "colour" if colour else found.filters or "")
            rank = seconds or 0.0
            if group not in best or rank > best[group][0]:
                best[group] = (rank, found)
        ranked = [f for _, f in sorted(best.values(), key=lambda b: (-b[0], b[1].key))]
        hubble_colour = [f for f in ranked if f.telescope == HUBBLE and f.colour]
        hubble_plain = [f for f in ranked if f.telescope == HUBBLE and not f.colour]
        webb = varied([f for f in ranked if f.telescope == WEBB], 4)
        old = varied(hubble_colour, 4)
        old += varied(hubble_plain, 4 - len(old))
        return old + webb

    @staticmethod
    def _shows(row: Any, name: str) -> bool:
        """Whether the object itself is in the picture, not only close to it."""
        if name in PLANETS:
            target = (plain(row["target_name"]) or "").casefold()
            # JUPITER-MAPS is Jupiter. JUPITER-PARALLEL is the sky beside it.
            pattern = rf"{name.casefold()}(-maps|-?\d+)?"
            return str(row["mtFlag"]) == "True" and bool(re.fullmatch(pattern, target))
        return inside(str(row["s_region"]), row["ra"], row["dec"])

    def picture(self, found: Found) -> bytes:
        url = "https://mast.stsci.edu/api/v0.1/Download/file"
        got = request(
            self.client, url, params=found.preview, max_bytes=60_000_000,
            max_seconds=90, timeout=30,
        )  # fmt: skip
        return shrink(open_picture(got.body), trim=True)


def projects(mission: str, rows: Iterable[Any]) -> list[str]:
    """Project numbers from MAST's list of observations, the longest total exposure first."""
    total: dict[str, float] = {}
    for row in rows:
        if mission == "hst":
            wanted = plain(row["sci_instrume"]) in ("ACS", "WFC3", "WFPC2")
            project, seconds = plain(row["sci_pep_id"]), number(row["sci_actual_duration"])
        else:
            kinds = ("NRC_IMAGE", "MIR_IMAGE", "NIS_IMAGE")
            wanted = plain(row["exp_type"]) in kinds and plain(row["access"]) == "PUBLIC"
            project, seconds = plain(row["program"]), number(row["duration"])
        if wanted and project and re.fullmatch(r"\d{1,6}", project):
            total[project] = total.get(project, 0) + (seconds or 0)
    most = 12 if mission == "hst" else 6
    return sorted(total, key=lambda p: (-total[p], p))[:most]


def inside(region: str, ra: float, dec: float) -> bool:
    """Whether a place is within the outline the archive gives, such as 'POLYGON 1 2 3 4 5 6'."""
    for shape in re.split(r"(?=POLYGON)", region.upper())[1:]:
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?(?:E-?\d+)?", shape.replace(
            "J2000", ""))]  # fmt: skip
        # Pictures are far smaller than the sky, so a flat map around the place is good enough.
        shrunk = math.cos(math.radians(dec))
        corners = [
            (((x - ra + 180) % 360 - 180) * shrunk, y - dec)
            for x, y in zip(numbers[::2], numbers[1::2], strict=False)
        ]
        crossings = 0
        for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1], strict=True):
            if (y1 > 0) != (y2 > 0) and x1 - y1 * (x2 - x1) / (y2 - y1) > 0:
                crossings += 1
        if crossings % 2:
            return True
    return False


def varied(found: list[Found], most: int) -> list[Found]:
    """Take one from each camera in turn, so that they are not all alike."""
    groups: dict[str, list[Found]] = {}
    for item in found:
        groups.setdefault(item.instrument, []).append(item)
    out: list[Found] = []
    while len(out) < most and any(groups.values()):
        for group in groups.values():
            if group and len(out) < most:
                out.append(group.pop(0))
    return out


# ---------------------------------------------------------------- ESO


class EsoCollector(ArchiveCollector):
    """ESO has no ready-made previews, so one is made from a small piece of the best image."""

    name = "eso"
    title = "European Southern Observatory archive"
    RADIUS = 0.03  # degrees shown in the preview
    WIDE = 0.05  # degrees. Narrower ones show a single star, not the object
    TELESCOPES = {
        "ESO-VISTA": "VISTA, Paranal", "ESO-VST": "VST, Paranal",
        "ESO-NTT": "New Technology Telescope, La Silla",
        "ESO-3.6": "ESO 3.6-metre telescope, La Silla",
    }  # fmt: skip

    def search(self, name: str, ra: float | None, dec: float | None) -> Iterable[Any]:
        from astroquery.eso import Eso

        if ra is None or dec is None:
            return []
        # Eso().query_tap() returns an empty table when ESO refuses a question, which would look
        # like "nothing found". Its TAP service says what went wrong.
        service = Eso().tap()
        impatient(service._session)
        question = " ".join(
            [
                "select top 500 dp_id, facility_name, instrument_name, filter, t_min, t_max,",
                "t_exptime, s_fov, s_pixel_scale, obs_creator_name, proposal_id",
                "from ivoa.ObsCore where dataproduct_type = 'image'",
                "and facility_name like 'ESO-%'",
                f"and intersects(s_region, circle('', {ra:.6f}, {dec:.6f}, 0.001)) = 1",
                f"and obs_release_date < '{clock.iso(clock.now())}'",
            ]
        )
        return [{**dict(r), "ra": ra, "dec": dec} for r in service.search(question).to_table()]

    def choose(self, rows: Iterable[Any], name: str) -> list[Found]:
        best: dict[tuple[str, str], tuple[float, Found]] = {}
        for row in rows:
            key, place = plain(row["dp_id"]), plain(row["facility_name"])
            camera = plain(row["instrument_name"])
            if not (key and place and camera and re.fullmatch(r"[\w.:+-]+", key, re.ASCII)):
                continue
            if (number(row["s_fov"]) or 0) <= self.WIDE:
                continue
            filters, seconds = plain(row["filter"]), number(row["t_exptime"])
            proposal, leader = plain(row["proposal_id"]), plain(row["obs_creator_name"])
            scale = number(row["s_pixel_scale"])
            # Four bytes a pixel. Larger than this is not worth fetching for a preview.
            light = scale and (2 * self.RADIUS * 3600 / scale) ** 2 * 4 < 30_000_000
            found = Found(
                key=f"eso:{key}",
                title=f"{name}, {camera}" + (f", {filters} filter" if filters else ""),
                taken_at=mjd(row["t_min"]),
                taken_until=mjd(row["t_max"]),
                telescope=self.TELESCOPES.get(
                    place, "Very Large Telescope, Paranal" if "VLT" in place else place
                ),
                instrument=camera,
                filters=filters,
                exposure_seconds=None if seconds is None else round(seconds, 1),
                colour=False,
                credit="ESO" + (f"/{leader}" if leader else "")
                + (f" (programme {proposal})" if proposal else ""),
                licence="CC BY 4.0",
                source_url=f"https://archive.eso.org/dataset/{key}",
                file_url=f"https://dataportal.eso.org/dataPortal/file/{key}",
                preview={
                    "ID": key,
                    "CIRCLE": f"{row['ra']:.6f} {row['dec']:.6f} {self.RADIUS}",
                } if light else None,
            )  # fmt: skip
            group = (camera, filters or "")
            rank = seconds or 0.0
            if group not in best or rank > best[group][0]:
                best[group] = (rank, found)
        ranked = [f for _, f in sorted(best.values(), key=lambda b: (-b[0], b[1].key))]
        chosen = varied(ranked, 4)
        # Only one is fetched, because each is several MB. It goes first.
        first = next((f for f in chosen if f.preview), None)
        rest = [replace(f, preview=None) for f in chosen if f is not first]
        return ([first] if first else []) + rest

    def picture(self, found: Found) -> bytes:
        got = request(
            self.client, "https://dataportal.eso.org/dataPortal/soda/sync", params=found.preview,
            max_bytes=40_000_000, max_seconds=90, timeout=60,
        )  # fmt: skip
        return shrink(read_fits(got.body)[1])


# ---------------------------------------------------------------- asking in the background


Status = Literal["done", "searching", "failed", "off", "not_searched"]


class Searches:
    """One quiet thread for each archive, because a search can take a minute."""

    def __init__(self, archives: list[ArchiveCollector]) -> None:
        self.archives = archives
        self._waiting: dict[str, queue.Queue[SkyObject]] = {a.name: queue.Queue() for a in archives}
        self._busy: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def start(self) -> None:
        for archive in self.archives:
            # Daemon threads: Astroquery cannot be interrupted, and must not hold up closing.
            threading.Thread(
                target=self._work, args=(archive,), name=archive.name, daemon=True
            ).start()

    def _work(self, archive: ArchiveCollector) -> None:
        while not archive.stop.is_set():
            try:
                obj = self._waiting[archive.name].get(timeout=0.5)
            except queue.Empty:
                continue
            self.run(archive, obj)

    def run(self, archive: ArchiveCollector, obj: SkyObject) -> None:
        try:
            archive.collect(json.dumps({"name": obj.name, "ra": obj.ra, "dec": obj.dec}))
        except SourceError:
            pass  # already logged and in the health report
        except Exception:
            if not archive.stop.is_set():
                log.exception("%s: a search had a problem", archive.name)
        finally:
            with self._lock:
                self._busy.discard((archive.name, obj.name))

    def state(self, archive: ArchiveCollector, obj: SkyObject) -> tuple[Status, str | None]:
        """Starts a search if one is needed. Returns its status, and a message if it failed."""
        if not archive.enabled:
            return "off", "Turned off in config.toml."
        if not archive.covers(obj):
            return "not_searched", "This archive is not searched for objects like this one."
        last = archive.searched(obj.name)
        if last and clock.now() - last < FRESH:
            return "done", None
        with self._lock:
            if (archive.name, obj.name) in self._busy:
                return "searching", None
            health = archive.health()
            due = health.next_check
            if health.status == "blocked":
                return "failed", "The archive refused access. See README.md."
            if health.status == "error" and due and due > clock.now():
                return "failed", f"{health.last_error}. It will be tried after {clock.iso(due)}."
            if len(self._busy) >= 20:
                return "failed", "Too many searches are waiting. Try again in a few minutes."
            self._busy.add((archive.name, obj.name))
            self._waiting[archive.name].put(obj)
        return "searching", None
