"""The only things Jarvis can do: a fixed list of ways to look at what the engine holds.

Each gives pieces of evidence, with a link to where they came from. Everything Jarvis says must be
backed by one. None of these can change anything, except that a report can be made.

Left out on purpose, because it goes to OpenAI: your exact location and the names of your files.
"""

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from engine import clock
from engine.api import models as m
from engine.astro.catalogue import normalise
from engine.errors import ApiError

log = logging.getLogger(__name__)
EVENT_TYPES = [
    "solar_flare", "geomagnetic_storm", "aurora_chance", "solar_radio_burst", "fireball",
    "asteroid_approach", "cosmic_alert",
]  # fmt: skip
CALLED = {
    "solar_flare": "flares?", "geomagnetic_storm": "storms?", "aurora_chance": "auroras?",
    "solar_radio_burst": "bursts?", "fireball": "fireballs?", "asteroid_approach": "asteroids?",
    "cosmic_alert": "gravitational waves?|neutrinos?|cosmic alerts?",
}  # fmt: skip
IMPACT = "hits?|hitting|impacts?|collides?|collisions?|strikes?"
ENGINE = "Observatory engine"
CALCULATED = "Engine calculation using NASA JPL DE440s"
CALCULATED_URL = "https://ssd.jpl.nasa.gov/planets/eph_export.html"
MOST = 20  # pieces of evidence from one look


Status = Literal["candidate", "confirmed", "retracted"]


@dataclass
class Evidence:
    title: str
    facts: dict[str, Any]
    source: str
    url: str | None = None
    event_id: str | None = None
    status: Status | None = None
    past_picture: bool = False
    rules_out: str = ""  # a pattern: what this shows is not so, unless said with a "no" or "not"
    id: str = ""

    def shown(self) -> dict[str, Any]:
        """What the model sees."""
        out = {"id": self.id, "title": self.title, "source": self.source, **self.facts}
        return out | ({"status": self.status} if self.status else {})

    @property
    def text(self) -> str:
        return json.dumps(self.shown() | {"id": ""}, ensure_ascii=False)


class Look(BaseModel):
    """What the model may ask for. All of it is checked again here."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    object: str | None = Field(None, max_length=100)
    types: list[str] | None = Field(None, max_length=10)
    since: m.When | None = None
    until: m.When | None = None
    days: int | None = Field(None, ge=0, le=366)


@dataclass
class Desk:
    """One question's worth of looking things up."""

    engine: Any
    question: str
    found: list[Evidence] = field(default_factory=list)
    report: m.ReportData | None = None
    looked: bool = False  # a lookup has worked
    stop: threading.Event = field(default_factory=threading.Event)
    until: float = math.inf  # on the time.monotonic clock

    def look(self, asked: Any) -> list[Evidence]:
        """Do one lookup. A problem is evidence too, so that Jarvis can say what went wrong."""
        try:
            look = Look.model_validate(asked)
            tool = TOOLS[look.tool][0]
        except (ValueError, KeyError):
            pieces = [self._problem("That is not something the engine can look up.")]
        else:
            try:
                pieces = tool(self, look)
                self.looked = True
            except ApiError as exc:
                pieces = [self._problem(exc.message)]
            except Exception:
                log.exception("Jarvis: looking up %s went wrong", look.tool)
                pieces = [self._problem("Looking that up went wrong.")]
        self.keep(pieces)
        return pieces

    def keep(self, pieces: list[Evidence]) -> None:
        for piece in pieces:
            piece.id = f"E{len(self.found) + 1}"
            self.found.append(piece)

    def nothing_looked_up(self) -> None:
        text = "Nothing has been looked up yet, so it is not known whether there is data."
        self.keep([self._problem(text)])

    @staticmethod
    def _problem(message: str) -> Evidence:
        return Evidence("Problem", {"problem": message}, ENGINE)

    # ---- helpers

    def time(self, at: datetime | None) -> str | None:
        """Such as 'Monday 21 December 2026, 21:41 UTC', with the owner's own time if different."""
        if at is None:
            return None
        zone = ZoneInfo(self.engine.config.location.time_zone)
        utc, own = at.astimezone(ZoneInfo("UTC")), at.astimezone(zone)
        text = f"{utc:%A} {utc.day} {utc:%B %Y, %H:%M} UTC"
        if own.utcoffset():
            text += f" ({own:%A} {own.day} {own:%B}, {own:%H:%M %Z} your time)"
        return text

    def span(self, look: Look, hours: int, longest: int = 366) -> tuple[datetime, datetime]:
        now = clock.now()
        until = look.until or now
        since = look.since or until - timedelta(
            days=look.days or 0, hours=0 if look.days else hours
        )
        if since >= until or until - since > timedelta(days=longest):
            raise ApiError(400, "bad_request", f"The time range must be at most {longest} days.")
        return since, until

    def name(self, look: Look) -> str:
        """Only names from the built-in list, or from the question itself, are ever looked up.

        A name can be sent on to SIMBAD, MAST or ESO, so the model must not be able to make one up.
        """
        name = (look.object or "").strip()
        if not name:
            raise ApiError(400, "bad_request", "No object was named.")
        plain, question = (normalise(t).replace(" ", "") for t in (name, self.question))
        if self.engine.catalogue.find(name) or (len(plain) > 1 and plain in question):
            return name
        raise ApiError(404, "object_not_found", f"No object called '{name}'.")

    def troubles(self, names: tuple[str, ...]) -> list[str]:
        """Sources that may have missed something, so that silence is not taken as news."""
        words = {
            "error": "is not answering", "blocked": "refused access", "off": "is turned off",
            "waiting": "has not been checked yet",
        }  # fmt: skip
        return [
            f"{h.title} {words[h.status]}"
            for h in self.engine.source_health()
            if h.name in names and h.status in words
        ]


# ---------------------------------------------------------------- events

WATCHERS = (
    "noaa_flares", "noaa_kp", "noaa_alerts", "jpl_fireballs", "jpl_approaches", "nasa_gcn",
    "callisto", "callisto_bursts", "flaresense",
)  # fmt: skip


def plain_details(details: dict[str, Any]) -> dict[str, Any]:
    """Short plain values only. Long texts from outside are not passed on."""
    return {
        k: v for k, v in details.items()
        if isinstance(v, int | float) or (isinstance(v, str) and len(v) <= 80)
    }  # fmt: skip


def event_evidence(desk: Desk, e: m.Event) -> Evidence:
    facts = {
        "type": e.type, "summary": e.summary[:600], "started": desk.time(e.started_at),
        "peak": desk.time(e.peak_at), "ended": desk.time(e.ended_at),
        "excitement_0_to_1": e.excitement, **plain_details(e.details),
    }  # fmt: skip
    return Evidence(
        e.title, {k: v for k, v in facts.items() if v is not None}, e.source, e.source_url, e.id,
        e.status, rules_out=IMPACT if e.type == "asteroid_approach" else "",
    )  # fmt: skip


def events(desk: Desk, look: Look) -> list[Evidence]:
    types = look.types or []
    if unknown := set(types) - set(EVENT_TYPES):
        raise ApiError(400, "bad_request", f"There are no events of type {sorted(unknown)}.")
    since, until = desk.span(look, 24)
    found, more = desk.engine.events.page(since=since, until=until, types=types, limit=MOST)
    count = {"confirmed": 0, "candidate": 0, "retracted": 0}
    for e in found:
        count[e.status] += 1
    summary = {
        "looked_for": types or "every type of event", "from": desk.time(since),
        "to": desk.time(until), "number_found": len(found), **count,
        "there_are_more": more is not None, "sources_with_problems": desk.troubles(WATCHERS),
        "note": "The log only has what the engine collected while it was running.",
    }  # fmt: skip
    missing = set(types or EVENT_TYPES) - {e.type for e in found} if more is None else set()
    absent = "|".join(CALLED[t] for t in EVENT_TYPES if t in missing)
    return [
        Evidence("Search of the event log", summary, ENGINE, rules_out=absent),
        *(event_evidence(desk, e) for e in found),
    ]


# ---------------------------------------------------------------- the Sun and the sky


def sun(desk: Desk, _: Look) -> list[Evidence]:
    data, _newest = desk.engine.sun()
    url = "https://www.spaceweather.gov/products/goes-x-ray-flux"
    out = []
    if data.xray:
        facts = {
            "level_now": data.xray.flare_class, "measured": desk.time(data.xray.observed_at),
            "out_of_date": data.xray.stale,
        }  # fmt: skip
        out.append(Evidence("The Sun's X-ray level", facts, "NOAA SWPC", url))
    if data.kp:
        kp = {
            "kp": data.kp.value, "storm_level": data.kp.g_scale or "below storm level",
            "from": desk.time(data.kp.period_start), "to": desk.time(data.kp.period_end),
            "out_of_date": data.kp.stale,
        }  # fmt: skip
        link = "https://www.spaceweather.gov/products/planetary-k-index"
        title = "The planetary K-index (geomagnetic activity)"
        calm = "" if data.kp.g_scale else "storms?|stormy"
        out.append(Evidence(title, kp, "NOAA SWPC", link, rules_out=calm))
    week = {
        "period": "the last 7 days", "number_of_flares": len(data.flares),
        "newest_first": [
            {"class": f.flare_class, "peak": desk.time(f.peak_at or f.started_at)}
            for f in data.flares[:MOST]
        ],
        "sources_with_problems": desk.troubles(("noaa_flares", "noaa_xray", "noaa_kp")),
    }  # fmt: skip
    strong = any(f.flare_class[:1] in "MX" for f in data.flares)
    weak = "" if strong else "strong|major|powerful"
    out.append(Evidence("Recent solar flares", week, "NOAA SWPC", url, rules_out=weak))
    return out


def tonight(desk: Desk, _: Look) -> list[Evidence]:
    data: m.TonightData = desk.engine.tonight()
    d, moon = data.darkness, data.moon
    night = {
        "sunset": desk.time(d.sunset), "dark_from": desk.time(d.dark_from),
        "dark_until": desk.time(d.dark_until), "sunrise": desk.time(d.sunrise),
        "moon_phase": moon.phase, "moon_lit_percent": round(moon.illumination * 100),
        "moon_rises": desk.time(moon.next_rise), "moon_sets": desk.time(moon.next_set),
        "note": data.note, "clouds": "The engine does not know if your sky is cloudy.",
    }  # fmt: skip
    out = [Evidence("Tonight's darkness and Moon", night, CALCULATED, CALCULATED_URL)]
    for o in data.objects[:10]:
        facts = {
            "type": o.type, "why": o.reason, "best_time": desk.time(o.best_time),
            "degrees_high_then": round(o.best_altitude), "direction": compass(o.best_azimuth),
            "magnitude": o.magnitude, "constellation": o.constellation,
        }  # fmt: skip
        out.append(Evidence(f"{o.name} tonight", facts, CALCULATED, CALCULATED_URL))
    return out


def sky_object(desk: Desk, look: Look) -> list[Evidence]:
    o: m.ObjectData = desk.engine.object(desk.name(look))
    facts = {
        "type": o.type, "also_called": [*o.designations, *o.aliases][:6],
        "constellation": o.constellation, "now": desk.time(o.time),
        "above_the_horizon_now": o.above_horizon, "degrees_high_now": round(o.altitude),
        "direction_now": compass(o.azimuth), "sky_dark_enough_now": o.dark_enough,
        "good_to_observe_now": o.observable_now, "rises": desk.time(o.next_rise),
        "highest": desk.time(o.next_highest.time) if o.next_highest else None,
        "degrees_high_at_highest": round(o.next_highest.altitude) if o.next_highest else None,
        "sets": desk.time(o.next_set), "pattern": o.visibility.replace("_", " "),
        "magnitude": o.magnitude, "distance_au": round(o.distance_au, 3) if o.distance_au else None,
        "warnings": [w.message for w in o.warnings],
        "clouds": "The engine does not know if your sky is cloudy.",
    }  # fmt: skip
    now = r"(is|are|can be seen) (now|currently|visible|up|high|above)|currently visible"
    down = "" if o.above_horizon else now
    title = f"{o.name} from your location"
    return [Evidence(title, facts, CALCULATED, CALCULATED_URL, rules_out=down)]


def compass(azimuth: float) -> str:
    names = ["north", "north-east", "east", "south-east", "south", "south-west", "west",
             "north-west"]  # fmt: skip
    return names[round(azimuth / 45) % 8]


# ---------------------------------------------------------------- satellites and asteroids


def satellite(desk: Desk, look: Look) -> list[Evidence]:
    engine = desk.engine
    wanted = normalise(look.object or "")
    if wanted in ("iss", normalise("International Space Station"), normalise("space station")):
        wanted = "25544"
    held = {o.norad_id: o for g in map(engine.celestrak.group, engine.celestrak.groups) if g
            for o in g.orbits}  # fmt: skip
    match = [o for o in held.values() if wanted in (str(o.norad_id), normalise(o.name))]
    match = match or [o for o in held.values() if len(wanted) > 3 and wanted in normalise(o.name)]
    if not match:
        raise ApiError(404, "satellite_not_found", "That satellite is not one the engine follows.")
    orbit = match[0]
    at, link = clock.now(), "https://celestrak.org/"
    source = "Engine calculation from CelesTrak orbits"
    out = []
    for place in engine.tracker.places(orbit, [at]):
        facts = {
            "now": desk.time(at), "over_latitude": round(place.lat, 1),
            "over_longitude": round(place.lon, 1), "height_km": round(place.altitude_km),
            "in_sunlight": place.sunlit, "orbit_measured": desk.time(orbit.epoch),
        }  # fmt: skip
        out.append(Evidence(f"{orbit.name} now", facts, source, link))
    days = min(max(look.days or 3, 1), 10)
    passes: m.PassesData = engine.passes(orbit.norad_id, days)
    summary = {
        "from": desk.time(passes.since), "to": desk.time(passes.until),
        "number_of_visible_passes": len(passes.passes),
        "orbit_too_old_to_trust": passes.orbit_stale,
        "note": "This satellite is too high and faint to see" if passes.note else
                "Only passes in a dark enough sky are listed. Clouds are not known.",
    }  # fmt: skip
    out.append(Evidence(f"Passes of {orbit.name} you could see", summary, source, link))
    for p in passes.passes[:10]:
        facts = {
            "starts": desk.time(p.start.time), "starts_in_the": compass(p.start.azimuth),
            "highest": desk.time(p.highest.time), "degrees_high": round(p.highest.altitude),
            "highest_in_the": compass(p.highest.azimuth), "ends": desk.time(p.end.time),
        }  # fmt: skip
        out.append(Evidence(f"A pass of {orbit.name}", facts, source, link))
    return out


def asteroids(desk: Desk, look: Look) -> list[Evidence]:
    data: m.ApproachesData = desk.engine.approaches(min(max(look.days or 7, 1), 60))
    link = "https://cneos.jpl.nasa.gov/ca/"
    summary = {
        "from": desk.time(data.since), "to": desk.time(data.until),
        "number_passing_within_19_moon_distances": len(data.approaches), "note": data.note,
    }  # fmt: skip
    out = [Evidence("Asteroids passing Earth", summary, "NASA JPL CNEOS", link, rules_out=IMPACT)]
    nearest = sorted(data.approaches, key=lambda a: a.distance_km)[:10]
    for a in nearest:
        facts = {
            "closest": desk.time(a.closest_at), "distance_km": a.distance_km,
            "moon_distances": a.distance_lunar, "speed_km_per_second": a.speed_km_s,
            "size_from_m": a.diameter_min_m, "size_to_m": a.diameter_max_m,
        }  # fmt: skip
        title = f"Asteroid {a.designation}" + (f" ({a.name})" if a.name else "")
        out.append(Evidence(title, facts, "NASA JPL CNEOS", link, a.event_id))
    return out


# ---------------------------------------------------------------- observatories, radio, pictures


def sites(desk: Desk, look: Look) -> list[Evidence]:
    data: m.SitesData = desk.engine.best_sites(desk.name(look))
    clouds = data.cloud_credit is not None
    good = [s for s in data.sites if s.possible]
    source = f"{CALCULATED}, observatory list from JPL" + (
        f". {data.cloud_credit}" if clouds else ""
    )
    summary = {
        "object": data.object, "now": desk.time(data.time),
        "observatories_checked": len(data.sites),
        "where_it_can_be_seen_now": len(good), "clouds_known": clouds, "note": data.note,
        "warnings": [w.message for w in data.warnings],
    }  # fmt: skip
    out = [Evidence(f"Observatories for {data.object}", summary, source, data.cloud_credit_url)]
    for s in good[:5]:
        facts = {
            "place": s.place.place, "possible_now": s.possible, "reasons": s.reasons,
            "degrees_high": round(s.object_altitude), "dark": s.dark,
            "cloud_percent": s.cloud_percent,
            "cloud_forecast_for": desk.time(s.cloud_forecast_for),
        }  # fmt: skip
        out.append(Evidence(s.name, facts, source, data.cloud_credit_url or s.source_url))
    return out


def radio(desk: Desk, look: Look) -> list[Evidence]:
    since, _until = desk.span(look, 24, 31)
    data: m.SpectrogramsData = desk.engine.spectrograms(None, since, 500)
    link = "https://www.e-callisto.org/"
    checks: dict[str, int] = {}
    for s in data.spectrograms:
        checks[s.burst_check] = checks.get(s.burst_check, 0) + 1
    scores = [s.burst_score for s in data.spectrograms if s.burst_score is not None]
    newest = max((s.ended_at for s in data.spectrograms), default=None)
    summary = {
        "from": desk.time(since), "to": desk.time(clock.now()),
        "spectra_held": len(data.spectrograms),
        "newest_data": desk.time(newest), "possible_bursts": checks.get("burst", 0),
        "no_burst_found": checks.get("no_burst", 0), "still_to_check": checks.get("waiting", 0),
        "not_checked_because_detector_is_off": checks.get("off", 0),
        "highest_score": max(scores, default=None), "score_needed": data.burst_threshold,
        "stations": [
            f"{r.station}: Sun {round(r.sun_altitude)} degrees high now"
            for r in data.receivers if r.sun_altitude is not None
        ],
        "sources_with_problems": desk.troubles(("callisto", "flaresense")), "note": data.note,
    }  # fmt: skip
    out = [Evidence("Solar radio observations", summary, "e-CALLISTO, FHNW", link)]
    for s in [s for s in data.spectrograms if s.burst_check == "burst"][:10]:
        facts = {
            "station": s.station, "from": desk.time(s.started_at), "to": desk.time(s.ended_at),
            "score": s.burst_score,
        }  # fmt: skip
        ident = s.event_ids[0] if s.event_ids else None
        event = desk.engine.events.get(ident) if ident else None
        out.append(Evidence(
            "Possible solar radio burst", facts, "e-CALLISTO with FlareSense", s.source_url, ident,
            event.status if event else "candidate",
        ))  # fmt: skip
    return out


def pictures(desk: Desk, look: Look) -> list[Evidence]:
    name = desk.name(look)
    data: m.ArchiveData = desk.engine.archive_images(name)
    for _ in range(20):  # a first search takes up to a minute
        waiting = any(s.status == "searching" for s in data.searches)
        if not waiting or time.monotonic() > desk.until or desk.stop.wait(2):
            break
        data = desk.engine.archive_images(name)
    summary = {
        "object": data.object, "pictures_held": len(data.images),
        "my_own": sum(i.origin == "mine" for i in data.images),
        "searches": {s.title: s.status.replace("_", " ") for s in data.searches},
        "note": "These are past observations. None is live.",
    }  # fmt: skip
    out = [Evidence(f"Pictures of {data.object}", summary, ENGINE, None, past_picture=True)]
    for i in data.images[:MOST]:
        facts = {
            "taken": desk.time(i.taken_at) or "date unknown", "telescope": i.telescope,
            "instrument": i.instrument, "filters": i.filters, "credit": i.credit,
            "taken_by_the_owner": i.origin == "mine",
        }  # fmt: skip
        source = "My photos" if i.origin == "mine" else i.credit
        out.append(Evidence(i.title[:150], facts, source, i.source_url, past_picture=True))
    return out


def health(desk: Desk, _: Look) -> list[Evidence]:
    reports = desk.engine.source_health()
    facts = {
        "sources": len(reports), "working": sum(r.status == "ok" for r in reports),
        "not_working": desk.troubles(tuple(r.name for r in reports)),
    }  # fmt: skip
    return [Evidence("The engine's data sources", facts, ENGINE)]


def make_report(desk: Desk, look: Look) -> list[Evidence]:
    if desk.report is None:  # one for each question
        since, until = desk.span(look, 24)
        desk.report = desk.engine.reports.create(None, since, until, explain=False)
    r = desk.report
    facts = {"title": r.title, "from": desk.time(r.since), "to": desk.time(r.until),
             "state": "being made now"}  # fmt: skip
    return [Evidence("A PDF report", facts, ENGINE)]


Tool = Callable[[Desk, Look], list[Evidence]]
RANGE = "since and until (ISO times with a zone), or days back from now. Default: 24 hours."
TOOLS: dict[str, tuple[Tool, str]] = {
    "events": (events, f"Things that happened. types: any of {', '.join(EVENT_TYPES)}. {RANGE}"),
    "sun": (sun, "The Sun now: X-ray level, geomagnetic activity, and flares of the last 7 days."),
    "tonight": (tonight, "Tonight: when it is dark, the Moon, and the best objects to look at."),
    "object": (sky_object, "Where one star, planet or deep-sky object is now, from the owner's "
               "location, and when it rises and sets. object: its name."),
    "satellite": (satellite, "Where a satellite is, and passes the owner could see. object: its "
                  "name, such as ISS. days: how far ahead, 1 to 10."),
    "asteroids": (asteroids, "Asteroids that will pass Earth. days: how far ahead, 1 to 60."),
    "sites": (sites, "Big observatories with a good view of something now. object: its name."),
    "radio": (radio, f"Solar radio observations and possible bursts. {RANGE}"),
    "pictures": (pictures, "Past pictures of an object: the owner's own, Hubble, Webb and ESO. "
                 "object: its name."),
    "health": (health, "Which of the engine's data sources are working."),
    "report": (make_report, "Makes a PDF report of events. Only if the owner asks for a report "
               f"or PDF. {RANGE}"),
}  # fmt: skip
