"""Turns NASA GCN's alert messages into events. The text in them is data, never instructions."""

import base64
import binascii
import hashlib
import io
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np

from engine import clock
from engine.api.models import SkyPlace
from engine.events.log import Draft, EventLog
from engine.events.scoring import scale
from engine.store.db import Database

log = logging.getLogger(__name__)
GCN = "NASA GCN"
LVK = "igwn.gwalert"
ICECUBE = "gcn.notices.icecube.gold_bronze_track_alerts"
EINSTEIN_PROBE = "gcn.notices.einstein_probe.wxt.alert"
SNEWS = "gcn.notices.snews2.coincidence"
TOPICS = {
    "gravitational_waves": LVK,
    "neutrinos": ICECUBE,
    "x_rays": EINSTEIN_PROBE,
    "supernovae": SNEWS,
}
MAX_MAP_ROWS = 2_000_000
DETECTORS = {"H1": "LIGO Hanford", "L1": "LIGO Livingston", "V1": "Virgo", "K1": "KAGRA"}
SOURCES = {
    "BBH": "two black holes merging",
    "BNS": "two neutron stars merging",
    "NSBH": "a neutron star and a black hole merging",
}
# How rarely chance alone would give an alert like this: years, then strength.
RARE_STRENGTH = [(-1.5, 0.25), (0.0, 0.4), (2.0, 0.55), (4.0, 0.65), (8.0, 0.7)]
P_ASTRO_STRENGTH = [(0.0, 0.2), (0.5, 0.45), (1.0, 0.8)]
SNR_STRENGTH = [(5.0, 0.25), (10.0, 0.35), (50.0, 0.7)]
YEAR = 365.25 * 86400
CAUTION = "This is an automatic alert and may turn out to be a false alarm."


@dataclass(frozen=True)
class Notice:
    alert: str  # the same for every message about one alert
    topic: str
    kind: str  # early_warning, preliminary, initial, subsequent, update or retraction
    issued: datetime
    body: dict[str, Any]  # what was sent, without the large map
    area: "Area | None" = None


@dataclass(frozen=True)
class Area:
    """Where in the sky, from a probability map."""

    ra: float
    dec: float
    radius: float  # degrees around the likeliest point that hold 90% of the probability
    square_degrees: float  # the smallest area that holds 90%


def when(text: Any) -> datetime:
    """GCN's times are UTC, and some do not say so."""
    # Python 3.11 and later accept any number of decimals.
    value = datetime.fromisoformat(str(text))
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def read_map(encoded: str) -> Area | None:
    """LIGO's map: each row is one patch of sky and its probability per steradian."""
    import astropy.units as u
    from astropy.io import fits
    from astropy_healpix import healpix_to_lonlat, level_to_nside, uniq_to_level_ipix

    try:
        raw = base64.b64decode(encoded, validate=True)
        with fits.open(io.BytesIO(raw), memmap=False, lazy_load_hdus=False) as file:
            table = file[1].data
            if not 0 < len(table) <= MAX_MAP_ROWS:
                raise ValueError("the map has an impossible size")
            patch = np.asarray(table["UNIQ"], dtype=np.int64)
            density = np.asarray(table["PROBDENSITY"], dtype=np.float64)
        level, index = uniq_to_level_ipix(patch)
        sides = level_to_nside(level)
        steradians = 4 * np.pi / (12 * sides.astype(np.float64) ** 2)
        chance = density * steradians
        if not np.all(np.isfinite(chance)) or not 0.9 < chance.sum() < 1.1:
            raise ValueError("the probabilities do not add up to 1")
        chance = chance / chance.sum()
        lon, lat = healpix_to_lonlat(index, sides, order="nested")
        ra, dec = lon.to_value(u.rad), lat.to_value(u.rad)
    except (ValueError, KeyError, IndexError, TypeError, OSError, AttributeError) as exc:
        log.warning("a sky map could not be read (%s: %s)", type(exc).__name__, exc)
        return None
    best = int(np.argmax(density))
    away = np.arccos(
        np.clip(
            np.sin(dec[best]) * np.sin(dec)
            + np.cos(dec[best]) * np.cos(dec) * np.cos(ra - ra[best]),
            -1,
            1,
        )
    )
    near = np.argsort(away)
    edge = min(int(np.searchsorted(np.cumsum(chance[near]), 0.9)), len(near) - 1)
    dense = np.argsort(-density)
    last = min(int(np.searchsorted(np.cumsum(chance[dense]), 0.9)), len(dense) - 1)
    return Area(
        ra=math.degrees(ra[best]) % 360,
        dec=math.degrees(dec[best]),
        radius=math.degrees(away[near[edge]]),
        square_degrees=float(np.degrees(np.degrees(steradians[dense][: last + 1].sum()))),
    )


def without_maps(value: Any) -> Any:
    """Maps are megabytes each. Keep their size and fingerprint instead."""
    if isinstance(value, dict):
        out = {}
        for name, item in value.items():
            if name in ("skymap", "combined_skymap", "healpix_file") and isinstance(item, str):
                digest = hashlib.sha256(item.encode()).hexdigest()
                out[name] = {"removed": True, "characters": len(item), "sha256": digest}
            else:
                out[name] = without_maps(item)
        return out
    return [without_maps(v) for v in value] if isinstance(value, list) else value


def read_notice(topic: str, raw: bytes) -> Notice | None:
    """None for test messages. Raises ValueError if it cannot be understood."""
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("not an object")
        return read_lvk(body) if topic == LVK else read_unified(topic, body)
    except (KeyError, TypeError, IndexError, binascii.Error, RecursionError) as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc


def read_lvk(body: dict[str, Any]) -> Notice | None:
    name = str(body["superevent_id"])
    if not re.fullmatch(r"S\d{6}[a-z]+", name):
        return None  # names that start with M or T are practice alerts
    kind = {"EARLYWARNING": "early_warning"}.get(body["alert_type"], body["alert_type"].lower())
    if kind not in ("early_warning", "preliminary", "initial", "update", "retraction"):
        raise ValueError(f"unknown alert type {kind!r}")
    area = None
    if kind != "retraction":
        event = body["event"]
        when(event["time"])
        both = body.get("external_coinc") or {}
        encoded = event.get("skymap") or both.get("combined_skymap")
        area = read_map(encoded) if isinstance(encoded, str) else None
    return Notice(name, LVK, kind, when(body["time_created"]), without_maps(body), area)


def read_unified(topic: str, body: dict[str, Any]) -> Notice | None:
    """The layout most other missions share."""
    # Einstein Probe's messages have no such field, and are all real.
    if body.get("alert_tense", "current" if topic == EINSTEIN_PROBE else None) != "current":
        return None
    ids = body.get("id") or body.get("event_name")
    ident = str(ids[0] if isinstance(ids, list) else ids)
    if ids is None or not 0 < len(ident) <= 200:
        raise ValueError("no ID")
    kind = str(body.get("alert_type", "initial"))
    if kind not in ("initial", "subsequent", "update", "retraction"):
        raise ValueError(f"unknown alert type {kind!r}")
    issued = when(body.get("alert_datetime") or body["trigger_time"])
    if kind != "retraction":
        when(body["trigger_time"])
    return Notice(f"{topic}:{ident}", topic, kind, issued, without_maps(body))


# ---------------------------------------------------------------- from messages to events


def often(years: float) -> str:
    if years >= 1000:
        return "less than once in 1,000 years"
    if years >= 1.5:
        return f"about once in {years:,.0f} years"
    if years > 0.67:
        return "about once a year"
    return f"about {1 / years:,.0f} times a year"


def rate(event: dict[str, Any], both: dict[str, Any]) -> float | None:
    """False alarms, as years between them. For the pair, if another observatory saw it too."""
    far = (
        both.get("time_sky_position_coincidence_far")
        or both.get("time_coincidence_far")
        or event.get("far")
    )
    return 1 / (float(far) * YEAR) if far else None


def lvk_draft(notice: Notice) -> Draft:
    event = notice.body["event"]
    kinds = {k: float(v) for k, v in (event.get("classification") or {}).items()}
    real = {k: v for k, v in kinds.items() if k in SOURCES}
    likeliest = max(real, key=lambda k: real[k]) if real else None
    noise = kinds.get("Terrestrial", 0.0)
    both = notice.body.get("external_coinc") or {}
    years = rate(event, both)
    checked = notice.kind in ("initial", "update")
    strength = scale(math.log10(years), RARE_STRENGTH) if years else 0.25
    strength += 0.25 * (kinds.get("BNS", 0.0) + kinds.get("NSBH", 0.0))
    strength *= 1 - 0.7 * noise
    seen = [DETECTORS.get(d, str(d)) for d in event.get("instruments") or []]
    parts = ["Detectors may have felt a ripple in space itself."]
    if likeliest and real[likeliest] >= 0.5:
        parts.append(f"The likeliest cause is {SOURCES[likeliest]}.")
    elif noise >= 0.5:
        parts.append("It is more likely to be noise than a real event.")
    if years and not both.get("observatory"):
        parts.append(f"Chance alone gives an alert like this {often(years)}.")
    if both.get("observatory"):
        parts.append(f"{both['observatory']} reported something at almost the same time.")
        if years:
            parts.append(f"Chance alone gives a pair like this {often(years)}.")
    parts.append(
        "People have checked it, but it is still called a candidate." if checked else CAUTION
    )
    title = "Possible gravitational wave"
    if likeliest and real[likeliest] >= 0.5:
        title += f" from {SOURCES[likeliest]}"
    area = notice.area
    return Draft(
        source=GCN,
        key=notice.alert,
        type="cosmic_alert",
        kind="cosmic alert",
        status="candidate",
        title=title,
        summary=" ".join(parts),
        strength=min(strength, 1.0),
        strength_reason=(
            f"chance alone gives this {often(years)}" if years else "no false alarm rate was given"
        ),
        started_at=when(event["time"]),
        original=notice.body,
        source_url=f"https://gracedb.ligo.org/superevents/{notice.alert}/view/",
        sky=SkyPlace(ra=area.ra, dec=area.dec, error_radius=round(area.radius, 2))
        if area
        else None,
        details={
            "messenger": "gravitational_wave",
            "name": notice.alert,
            "notice": notice.kind,
            "notice_time": clock.iso(notice.issued),
            "checked_by_people": checked,
            "detectors": seen,
            "false_alarm_every_years": float(f"{years:.3g}") if years else None,
            "classification": kinds or None,
            "area_90_square_degrees": round(area.square_degrees) if area else None,
            "containment": 0.9 if area else None,
        },
    )


def place(body: dict[str, Any]) -> SkyPlace | None:
    ra, dec = body.get("ra"), body.get("dec")
    if ra is None or dec is None:
        return None
    error = body.get("ra_dec_error")
    if isinstance(error, list):  # an ellipse: long axis, short axis, angle
        error = error[0] if error else None
    radius = float(error) if error is not None else None
    if not (0 <= float(ra) <= 360 and -90 <= float(dec) <= 90):
        raise ValueError("impossible position")
    return SkyPlace(ra=float(ra) % 360, dec=float(dec), error_radius=radius)


def unified_draft(notice: Notice) -> Draft:
    body = notice.body
    sky = place(body)
    details: dict[str, Any] = {
        "notice": notice.kind,
        "notice_time": clock.iso(notice.issued),
        "containment": body.get("containment_probability", 0.9)
        if sky and sky.error_radius is not None
        else None,
    }
    if notice.topic == ICECUBE:
        likely = float(body["p_astro"]) if body.get("p_astro") is not None else None
        names = body.get("event_name") or []
        details |= {
            "messenger": "neutrino",
            "name": names[0] if names else None,
            "probability_from_space": likely,
            "energy_tev": body.get("nu_energy"),
        }
        chance = f" There is about a {likely:.0%} chance that it came from deep space."
        return cosmic(
            notice, sky, details,
            title="Possible neutrino from deep space",
            summary="IceCube, a detector in the ice at the South Pole, caught a high-energy "
            f"neutrino.{chance if likely is not None else ''} {CAUTION}",
            strength=scale(likely, P_ASTRO_STRENGTH) if likely is not None else 0.2,
            reason=f"{likely:.0%} chance of being from space"
            if likely is not None else "no probability was given",
            link="https://gcn.nasa.gov/missions/icecube",
        )  # fmt: skip
    if notice.topic == EINSTEIN_PROBE:
        clear = float(body["image_snr"]) if body.get("image_snr") is not None else None
        details |= {"messenger": "x_ray", "name": None, "signal_to_noise": clear}
        return cosmic(
            notice, sky, details,
            title="Possible new X-ray source",
            summary="The Einstein Probe satellite saw X-rays from a place where it expected none. "
            f"It could be a distant explosion or a flaring star. {CAUTION}",
            strength=scale(clear, SNR_STRENGTH) if clear is not None else 0.25,
            reason=f"signal {clear:g} times the noise"
            if clear is not None else "no signal strength was given",
            link="https://gcn.nasa.gov/missions/einstein-probe",
        )  # fmt: skip
    if notice.topic == SNEWS:
        status = body.get("detector_status") or {}
        seen = sorted(str(k) for k, v in status.items() if v == "triggered")
        details |= {"messenger": "neutrino", "name": None, "detectors": seen}
        return cosmic(
            notice, sky, details,
            title="Possible supernova in or near our galaxy",
            summary="Several neutrino detectors were triggered together"
            f"{' (' + ', '.join(seen) + ')' if seen else ''}. A star collapsing nearby would do "
            f"this, hours before its light arrives. {CAUTION}",
            strength=1.0,
            reason="a nearby supernova is seen only a few times in a century",
            link="https://gcn.nasa.gov/missions/snews",
        )  # fmt: skip
    raise ValueError(f"no rules for {notice.topic}")


def cosmic(
    notice: Notice,
    sky: SkyPlace | None,
    details: dict[str, Any],
    *,
    title: str,
    summary: str,
    strength: float,
    reason: str,
    link: str,
) -> Draft:
    return Draft(
        source=GCN,
        key=notice.alert,
        type="cosmic_alert",
        kind="cosmic alert",
        status="candidate",
        title=title,
        summary=summary,
        strength=strength,
        strength_reason=reason,
        started_at=when(notice.body["trigger_time"]),
        original=notice.body,
        source_url=link,
        sky=sky,
        details=details,
    )


def to_draft(notice: Notice) -> Draft:
    try:
        return lvk_draft(notice) if notice.topic == LVK else unified_draft(notice)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc


def record_notice(db: Database, events: EventLog, notice: Notice) -> str:
    """Returns what happened. The newest message wins, whatever order they arrive in."""
    known = events.by_key(GCN, notice.alert)
    weak = notice.topic == LVK and notice.kind != "retraction"
    if weak and not notice.body["event"].get("significant", True) and known is None:
        return "ignored"  # several a day, nearly all of them noise
    draft = to_draft(notice) if notice.kind != "retraction" else None
    newer = db.one(
        "SELECT 1 FROM gcn_notices WHERE alert = ? AND (issued > ? OR "
        "(issued = ? AND kind = 'retraction'))",
        notice.alert,
        clock.iso(notice.issued),
        clock.iso(notice.issued),
    )
    if newer is None:
        if draft:
            events.save(draft)
        elif known:
            events.retract(GCN, notice.alert, "The people who sent this alert have withdrawn it.")
    # Kept last, so a failure above means the message is tried again.
    with db.transaction() as sql:
        sql.execute(
            "INSERT OR IGNORE INTO gcn_notices "
            "(alert, issued, kind, topic, received_at, body) VALUES (?, ?, ?, ?, ?, ?)",
            (
                notice.alert,
                clock.iso(notice.issued),
                notice.kind,
                notice.topic,
                clock.iso(clock.now()),
                json.dumps(notice.body, ensure_ascii=False, sort_keys=True),
            ),
        )
    return "older" if newer else notice.kind
