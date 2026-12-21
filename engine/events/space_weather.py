"""Turns NOAA's flares, Kp values and alert messages into events."""

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from engine import clock
from engine.events.log import Draft, EventLog
from engine.events.scoring import Relevance, scale
from engine.store.db import Database

NOAA = "NOAA SWPC"
FLARE_URL = "https://www.spaceweather.gov/products/goes-x-ray-flux"
KP_URL = "https://www.spaceweather.gov/products/planetary-k-index"
ALERT_URL = "https://www.spaceweather.gov/products/alerts-watches-and-warnings"

FLARE_STRENGTH = [(-7.0, 0.0), (-6.0, 0.15), (-5.0, 0.4), (-4.0, 0.7), (-3.0, 1.0)]
STORM_STRENGTH = [(4.0, 0.25), (5.0, 0.4), (6.0, 0.55), (7.0, 0.7), (8.0, 0.85), (9.0, 1.0)]
STORM_WORDS = {1: "minor", 2: "moderate", 3: "strong", 4: "severe", 5: "extreme"}
INTERVAL = timedelta(hours=3)
# Position of the northern geomagnetic dipole pole (IGRF, about 2025). It moves very slowly.
POLE = (80.9, -72.8)
# NOAA, "Tips on Viewing the Aurora": the edge is near 66 degrees at Kp 0 and moves 2 degrees
# for each Kp. From a good spot it can be seen from about 1000 km away, which is 9 degrees.
AURORA_REACH = 9.0
AURORA_CAUTION = (
    "This is a chance, not a forecast of what you will see. You also need a dark, clear sky, "
    "away from city lights."
)


# ---------------------------------------------------------------- the observer


@dataclass(frozen=True)
class Observer:
    """What scoring needs to know about my location. Everything may be unknown."""

    latitude: float | None
    longitude: float | None
    sun_altitude: Callable[[datetime], float | None]

    @property
    def geomagnetic_latitude(self) -> float | None:
        if self.latitude is None or self.longitude is None:
            return None
        lat, pole = math.radians(self.latitude), math.radians(POLE[0])
        turn = math.radians(self.longitude - POLE[1])
        sine = math.sin(lat) * math.sin(pole) + math.cos(lat) * math.cos(pole) * math.cos(turn)
        return math.degrees(math.asin(sine))

    def flare(self, at: datetime) -> Relevance | None:
        altitude = self.sun_altitude(at)
        if altitude is None:
            return None
        if altitude > 0:
            return Relevance(1.0, "the Sun was up at your location")
        return Relevance(0.3, "the Sun was below the horizon at your location")

    def aurora(self, kp: float) -> Relevance | None:
        latitude = self.geomagnetic_latitude
        if latitude is None:
            return None
        edge = 66 - 2 * kp
        if abs(latitude) >= edge:
            return Relevance(1.0, "aurora could reach your latitude at this level")
        if abs(latitude) >= edge - AURORA_REACH:
            return Relevance(0.6, "aurora could be low on the horizon at your latitude")
        return Relevance(0.1, "aurora is unlikely to be visible from your latitude at this level")


# ---------------------------------------------------------------- flares


def flare_flux(text: str | None) -> float | None:
    """'M2.1' is 2.1e-5 watts per square metre."""
    match = re.fullmatch(r"([ABCMX])(\d+(?:\.\d+)?)", (text or "").strip())
    if not match:
        return None
    return float(match[2]) * 10.0 ** ("ABCMX".index(match[1]) - 8)


def flare_class(flux: float) -> str:
    letter = min(max(math.floor(math.log10(flux) + 8 + 1e-9), 0), 4)
    number = math.floor(flux / 10.0 ** (letter - 8) * 10 + 1e-6) / 10
    return f"{'ABCMX'[letter]}{number:.1f}"


def flare_word(flux: float) -> str:
    for limit, word in ((1e-3, "extreme"), (1e-4, "strong"), (1e-5, "moderate"), (1e-6, "small")):
        if flux >= limit * (1 - 1e-9):
            return word
    return "very small"


def flare_draft(flare: Any, observer: Observer) -> Draft | None:
    """`flare` is one entry from NOAA's flare list."""
    flux = flare_flux(flare.max_class)
    if flux is None:
        return None
    word = flare_word(flux)
    article = "An" if word == "extreme" else "A"
    if flare.max_time:
        summary = f"{article} {word} flare peaked at {flare.max_time:%H:%M} UTC."
    else:
        summary = f"{article} {word} flare is in progress."
    return Draft(
        source=NOAA,
        key=f"flare:{clock.iso(flare.begin_time)}",
        type="solar_flare",
        kind="flare",
        title=f"{flare.max_class} solar flare",
        summary=summary,
        strength=round(scale(math.log10(flux), FLARE_STRENGTH), 3),
        strength_reason=f"{flare.max_class[0]} class, {word}",
        relevance=observer.flare(flare.max_time or flare.begin_time),
        started_at=flare.begin_time,
        peak_at=flare.max_time,
        ended_at=flare.end_time,
        source_url=FLARE_URL,
        details={"class": flare.max_class, "satellite": f"GOES-{flare.satellite}"},
        original=flare.model_dump(mode="json"),
    )


def record_flares(log: EventLog, flares: list[Any], observer: Observer) -> None:
    smallest = flare_flux(log.config.alerts.minimum_flare_class) or 1e-5
    for flare in flares:
        draft = flare_draft(flare, observer)
        if draft is None:
            continue
        flux = flare_flux(flare.max_class) or 0
        # One that NOAA later makes smaller is still the same event, so keep it up to date.
        if flux >= smallest * (1 - 1e-9) or log.by_key(NOAA, draft.key):
            log.save(draft)


# ---------------------------------------------------------------- geomagnetic storms


def storm_level(k: float) -> int:
    return min(max(math.floor(k + 1e-9) - 4, 0), 5)


def save_kp(db: Database, column: str, values: dict[datetime, float]) -> None:
    if column not in ("kp", "alert_k"):
        raise ValueError(column)
    # NOAA corrects its Kp values, but an alert level that was reached stays reached.
    value_now = "excluded.kp" if column == "kp" else "max(coalesce(alert_k, 0), excluded.alert_k)"
    with db.transaction() as tx:
        for start, value in values.items():
            tx.execute(
                f"INSERT INTO kp_intervals (start, {column}) VALUES (?, ?) "  # noqa: S608
                f"ON CONFLICT (start) DO UPDATE SET {column} = {value_now}",
                (clock.iso(start), value),
            )


def record_storms(db: Database, log: EventLog, observer: Observer) -> None:
    """Neighbouring 3-hour periods at or above the limit make one storm."""
    since = clock.now() - timedelta(days=40)
    limit = log.config.alerts.minimum_kp
    values: dict[datetime, tuple[float | None, float | None]] = {
        datetime.fromisoformat(r["start"]): (r["kp"], r["alert_k"])
        for r in db.all("SELECT * FROM kp_intervals WHERE start >= ?", clock.iso(since))
    }
    top = {t: max(v for v in pair if v is not None) for t, pair in values.items()}
    storms: list[list[datetime]] = []
    for start in sorted(t for t, value in top.items() if value >= limit):
        if storms and start - storms[-1][-1] == INTERVAL:
            storms[-1].append(start)
        else:
            storms.append([start])

    known = {
        key: {datetime.fromisoformat(p) for p in original["periods"]}
        for key, event, original in log.of_type("geomagnetic_storm", since)
        if event.source == NOAA
    }
    used: set[str] = set()
    for storm in storms:
        same = [k for k, periods in known.items() if k not in used and periods & set(storm)]
        key = same[0] if same else f"storm:{clock.iso(storm[0])}"
        used.add(key)
        log.save(_storm_draft(key, storm, values, top, observer))
        for other in same[1:]:
            used.add(other)
            log.retract(NOAA, other, "Now counted as part of a longer storm.")
    for key, periods in known.items():
        # Only when NOAA itself lowered every value, not when the limit in the config changed.
        now = [top[p] for p in periods if p in top]
        if key not in used and now and max(now) < min(limit, 5):
            log.retract(NOAA, key, "NOAA lowered the Kp values, so this was not a storm after all.")


def _storm_draft(
    key: str,
    storm: list[datetime],
    values: dict[datetime, tuple[float | None, float | None]],
    top: dict[datetime, float],
    observer: Observer,
) -> Draft:
    peak = max(top[t] for t in storm)
    level = storm_level(peak)
    finish = storm[-1] + INTERVAL
    over = any(t >= finish and pair[0] is not None for t, pair in values.items())
    name = f"G{level} geomagnetic storm" if level else "Unsettled geomagnetic field"
    word = f"{STORM_WORDS[level]} (G{level})" if level else "below storm level"
    measured = max((values[t][0] or 0 for t in storm), default=0)
    figure = f"Kp index reached {measured:g}" if measured >= peak else f"K-index reached {peak:g}"
    return Draft(
        source=NOAA,
        key=key,
        type="geomagnetic_storm",
        kind="storm",
        title=name,
        summary=f"The planetary {figure}, which is {word}.",
        strength=round(scale(peak, STORM_STRENGTH), 3),
        strength_reason=f"K-index {peak:g}, {word}",
        relevance=observer.aurora(peak),
        started_at=storm[0],
        ended_at=finish if over else None,
        source_url=KP_URL,
        details={
            "kp": measured or None,
            "g_scale": level or None,
            "strongest_period_start": clock.iso(max(storm, key=lambda t: top[t])),
        },
        original={
            "periods": [clock.iso(t) for t in storm],
            "kp": [values[t][0] for t in storm],
            "alert_k": [values[t][1] for t in storm],
        },
    )


# ---------------------------------------------------------------- alert messages


@dataclass
class Message:
    code: str
    serial: str
    issued: datetime
    text: str
    action: str = ""  # watch, warning, alert, extend or cancel
    refers_to: str | None = None
    k: int = 0
    start: datetime | None = None
    end: datetime | None = None
    days: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"{self.code}:{self.serial}"


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.strptime(text.strip(), "%Y %b %d %H%M UTC").replace(tzinfo=UTC)


def _field(name: str, text: str) -> str | None:
    match = re.search(rf"^{name}:[ \t]*(.*?)[ \t]*$", text, re.MULTILINE)
    return match[1] if match else None


def read_message(raw: str) -> Message | None:
    """One NOAA message, or None if it is not about geomagnetic activity."""
    text = raw.replace("\r", "")
    code, serial = _field("Space Weather Message Code", text), _field("Serial Number", text)
    issued = _time(_field("Issue Time", text))
    if not code or not serial or not issued:
        raise ValueError("message without a code, serial number or issue time")
    if not re.fullmatch(r"(WATA\d\d|WARK0\d|ALTK0\d)", code):
        return None
    message = Message(code, serial, issued, text)
    if re.search(r"^CANCEL ", text, re.MULTILINE):
        message.action = "cancel"
        old = _field("Cancel Serial Number", text)
        message.refers_to = f"{code}:{old}" if old else None
    elif code.startswith("WATA"):
        message.action = "watch"
        _read_watch(message)
    elif code.startswith("WARK"):
        old = _field("Extension to Serial Number", text)
        message.action = "extend" if old else "warning"
        message.refers_to = f"{code}:{old}" if old else None
        message.k = int(code[-1])
        message.start = _time(_field("Valid From", text))
        message.end = _time(_field("Now Valid Until", text) or _field("Valid To", text))
    else:
        message.action = "alert"
        message.k = int(code[-1])
        reached = _time(_field("Threshold Reached", text)) or issued
        period = re.match(r"(\d\d)00-\d\d00", _field("Synoptic Period", text) or "")
        hour = int(period[1]) if period else reached.hour // 3 * 3
        start = reached.replace(hour=hour, minute=0)
        # Just after midnight, a message can be about the last period of the day before.
        message.start = start - timedelta(days=1) if start > reached else start
        message.end = message.start + INTERVAL
    return message


def _read_watch(message: Message) -> None:
    days = []
    for month, day, level in re.findall(r"([A-Z][a-z]{2}) (\d\d) *: +(None|G\d)", message.text):
        date = datetime.strptime(f"{message.issued.year} {month} {day}", "%Y %b %d")
        date = date.replace(tzinfo=UTC)
        if date < message.issued - timedelta(days=180):  # written in December about January
            date = date.replace(year=date.year + 1)
        if level != "None":
            days.append((date, int(level[1])))
    if days:
        message.k = max(level for _, level in days) + 4
        message.start = days[0][0]
        message.end = days[-1][0] + timedelta(days=1)
        message.days = [f"{date:%Y-%m-%d} G{level}" for date, level in days]


def _day(at: datetime) -> str:
    return f"{at.day} {at:%B}"


def _chance_draft(key: str, message: Message, observer: Observer, original: list[str]) -> Draft:
    level = storm_level(message.k)
    word = STORM_WORDS.get(level, "minor")
    relevance = observer.aurora(message.k)
    kind = "watch" if message.action == "watch" else "warning"
    if message.start is None or message.end is None:
        raise ValueError("a chance of aurora needs a start and an end")
    if message.action == "watch":
        last = message.end - timedelta(days=1)
        dates = f"{_day(message.start)}"
        if last > message.start:
            dates += f" to {_day(last)}"
        expected = f"NOAA predicted a {word} (G{level}) geomagnetic storm for {dates} (UTC)."
    else:
        first = f"{message.start:%H:%M} on {_day(message.start)}"
        last_time = f"{message.end:%H:%M} on {_day(message.end)}"
        expected = (
            f"NOAA expected the K-index to reach {message.k} between {first} and {last_time} (UTC)."
        )
    place = f" At this level, {relevance.reason}." if relevance else ""
    place = place.replace(" at this level.", ".")
    return Draft(
        source=NOAA,
        key=key,
        type="aurora_chance",
        kind="aurora chance",
        status="candidate",
        title=f"Chance of aurora: {f'G{level}' if level else f'K{message.k}'} storm {kind}",
        summary=f"{expected}{place} {AURORA_CAUTION}",
        strength=round(scale(message.k, STORM_STRENGTH), 3),
        strength_reason=f"K-index {message.k} expected",
        relevance=relevance,
        started_at=message.start,
        ended_at=message.end,
        source_url=ALERT_URL,
        details={"expected_k": message.k, "g_scale": level or None, "days": message.days,
                 "noaa_message": message.ref},
        original={"messages": original},
    )  # fmt: skip


def record_messages(
    db: Database, log: EventLog, messages: list[Message], observer: Observer
) -> None:
    """Follow NOAA's serial numbers, so changes land on the event they belong to."""
    limit = log.config.alerts.minimum_kp
    alerts: dict[datetime, float] = {}
    cancelled: dict[str, str] = {}
    # NOAA repeats some messages exactly, and sometimes sends a changed one with the same number.
    unique = {(m.ref, m.text): m for m in messages}.values()
    seen = "SELECT 1 FROM noaa_messages WHERE ref = ? AND message = ?"
    new = [m for m in unique if not db.one(seen, m.ref, m.text)]
    for message in sorted(new, key=lambda m: (m.issued, m.serial)):
        key: str | None = None
        row = db.one(
            "SELECT event_key FROM noaa_messages WHERE ref = ? AND event_key IS NOT NULL",
            message.refers_to or message.ref,
        )
        previous = row["event_key"] if row else None
        if message.action == "alert":
            if message.start:
                alerts[message.start] = max(alerts.get(message.start, 0), message.k)
        elif message.action == "cancel":
            key = previous
            if key:
                cancelled[key] = (
                    f"NOAA cancelled this on {_day(message.issued)} at {message.issued:%H:%M} UTC."
                )
        elif message.start and message.end and message.k >= limit:
            if message.action == "watch":
                previous = previous or _watch_it_replaces(db, log, message)
            key = previous or f"alert:{message.ref}"
            cancelled.pop(key, None)
            texts = [
                r["message"]
                for r in db.all("SELECT message FROM noaa_messages WHERE event_key = ?", key)
            ]
            log.save(_chance_draft(key, message, observer, [*texts, message.text]))
        elif message.action == "watch" and (key := _watch_it_replaces(db, log, message)):
            cancelled[key] = "NOAA no longer predicts a storm of this level."
        with db.transaction() as tx:
            tx.execute(
                "INSERT INTO noaa_messages (ref, issued, message, event_key) VALUES (?, ?, ?, ?)",
                (message.ref, clock.iso(message.issued), message.text, key),
            )
    # Last, because NOAA cancels a watch seconds before it sends the replacement.
    for key, why in cancelled.items():
        log.retract(NOAA, key, why)
    if alerts:
        save_kp(db, "alert_k", alerts)
        record_storms(db, log, observer)


def _watch_it_replaces(db: Database, log: EventLog, message: Message) -> str | None:
    """A new watch replaces all earlier ones that were not over yet when it was sent."""
    if "SUPERSEDES" not in message.text:
        return None
    since = message.issued - timedelta(days=5)
    rows = db.all(
        "SELECT DISTINCT event_key FROM noaa_messages WHERE event_key IS NOT NULL "
        "AND ref LIKE 'WATA%' AND issued >= ? ORDER BY issued DESC",
        clock.iso(since),
    )
    for row in rows:
        event = log.by_key(NOAA, row["event_key"])
        if event and event.ended_at and event.ended_at > message.issued:
            return str(row["event_key"])
    return None
