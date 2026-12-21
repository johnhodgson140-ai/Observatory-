"""Solar radio bursts: what the detector found, checked against e-CALLISTO's published list."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

from engine import clock
from engine.collectors.callisto import Burst, BurstList, file_url
from engine.events.log import Draft, EventLog, event_id
from engine.events.scoring import scale

SOURCE = "e-CALLISTO with FlareSense"
TYPE = "solar_radio_burst"
QUARTER = 15 * 60
# The published times are whole minutes, and station clocks differ a little.
SLACK = timedelta(minutes=1)
MISSES = "The detector makes mistakes and misses some bursts."


def quarter(at: datetime) -> datetime:
    """The quarter hour a 15-minute file belongs to. Files can start a second early or late."""
    return datetime.fromtimestamp(round(at.timestamp() / QUARTER) * QUARTER, at.tzinfo)


def matching(found: Sequence[dict[str, Any]], bursts: Iterable[Burst]) -> list[Burst]:
    """Published bursts at the same time that name one of the stations that found it."""
    stations = {f["station"].casefold() for f in found}
    since = min(clock_time(f["started_at"]) for f in found)
    until = max(clock_time(f["ended_at"]) for f in found)
    return [
        b
        for b in bursts
        if b.start <= until + SLACK
        and b.end + timedelta(minutes=1) >= since - SLACK
        and stations & {s.casefold() for s in b.stations}
    ]


def clock_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def event_key(started_at: str) -> str:
    return f"burst:{clock.iso(quarter(clock_time(started_at)))}"


def event_of(started_at: str) -> str:
    return event_id(SOURCE, event_key(started_at))


def record_detections(events: EventLog, rows: Iterable[Any], published: BurstList) -> None:
    """Rows are detections from the spectrograms table. One event for each quarter hour."""
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        key = event_key(row["started_at"])
        if key not in groups:
            old = events.original(SOURCE, key)
            groups[key] = {f["file"]: f for f in old["found"]} if old else {}
        groups[key][row["name"]] = {
            "spectrogram_id": row["id"],
            "file": row["name"],
            "station": row["station"],
            "receiver": row["receiver"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "score": row["score"],
            "detector": row["detector"],
        }
    for key, found in groups.items():
        events.save(to_draft(key, list(found.values()), published))


def record_list(events: EventLog, published: BurstList) -> None:
    """A new list can confirm earlier candidates, or take a confirmation back."""
    if not published.days:
        return
    since = clock.now() - timedelta(days=70)
    first, last = min(published.days), max(published.days)
    for key, _, original in events.of_type(TYPE, since):
        day = clock_time(key.removeprefix("burst:")).date()
        if first <= day <= last:
            events.save(to_draft(key, original["found"], published))


def to_draft(key: str, found: list[dict[str, Any]], published: BurstList) -> Draft:
    found.sort(key=lambda f: (-f["score"], f["file"]))
    best = found[0]
    since = min(clock_time(f["started_at"]) for f in found)
    until = max(clock_time(f["ended_at"]) for f in found)
    names = list(dict.fromkeys(f["station"] for f in found))
    where = " and ".join(names) if len(names) < 3 else f"{len(names)} stations"
    listed = matching(found, published.bursts)
    reported = quarter(since).date() in published.days
    details: dict[str, Any] = {
        "score": best["score"],
        "found_by": [
            {k: f[k] for k in ("station", "receiver", "score", "spectrogram_id")} for f in found
        ],
        "window_start": clock.iso(since),
        "window_end": clock.iso(until),
        "in_published_list": bool(listed) if reported else None,
        "published": [
            {
                "type": b.kind,
                "intensity": b.intensity,
                "started_at": clock.iso(b.start),
                "ended_at": clock.iso(b.end),
                "stations": len(b.stations),
            }
            for b in listed
        ],
    }
    if listed:
        kinds = list(dict.fromkeys(b.kind for b in listed if b.kind))
        kind = f"type {' and '.join(kinds)} " if kinds else ""
        most = max(len(b.stations) for b in listed)
        intensity = max((b.intensity or 1) for b in listed)
        strength = scale(intensity, [(1, 0.3), (2, 0.5), (3, 0.7)])
        reason = f"intensity {intensity} of 3 in the published list"
        if {"II", "IV"} & set(kinds):  # these often come with a cloud of gas leaving the Sun
            strength, reason = max(strength, 0.75), "a type often linked to solar eruptions"
        return Draft(
            source=SOURCE,
            key=key,
            type=TYPE,
            title=f"Solar radio burst{f' ({kind.strip()})' if kind else ''}",
            summary=f"The Sun gave off a burst of radio waves. FlareSense found it in data from "
            f"{where}, and e-CALLISTO's published list confirms it, with {most} stations.",
            status="confirmed",
            strength=strength,
            strength_reason=reason,
            started_at=min(b.start for b in listed),
            ended_at=max(b.end for b in listed),
            original={"found": found, "published": [b.line for b in listed]},
            source_url=file_url(best["file"]),
            kind="radio burst",
            details=details,
        )
    doubt = " e-CALLISTO's published list does not have it." if details[
        "in_published_list"] is False else ""  # fmt: skip
    return Draft(
        source=SOURCE,
        key=key,
        type=TYPE,
        title="Possible solar radio burst",
        summary=f"An automatic detector found what may be a burst of radio waves from the Sun, "
        f"somewhere between {since:%H:%M} and {until:%H:%M} UTC, in data from {where}. "
        f"{MISSES}{doubt}",
        status="candidate",
        strength=0.1 if doubt else 0.3,
        strength_reason=f"the detector's score is {best['score']:.2f}",
        started_at=since,
        ended_at=until,
        original={"found": found, "published": []},
        source_url=file_url(best["file"]),
        kind="radio burst",
        details=details,
    )
