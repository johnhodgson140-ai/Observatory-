"""Has the engine had a good day? Run this while the engine is running.

    uv run python scripts/check_day.py

It asks NOAA once for its own flare list and compares it with the events the engine stored.
"""

import sqlite3
import sys
from datetime import UTC, datetime, timedelta

import httpx

from engine import clock
from engine.collectors.base import USER_AGENT
from engine.collectors.noaa import SITE, Flare, FlareCollector, read_rows
from engine.config import load_config
from engine.events.space_weather import flare_flux


def main() -> int:
    config = load_config()
    base = f"http://127.0.0.1:{config.api.port}/api/v1"
    good = True

    def say(passed: bool, text: str) -> None:
        nonlocal good
        good = good and passed
        print(("PASS  " if passed else "FAIL  ") + text)

    try:
        health = httpx.get(f"{base}/health", timeout=10).json()["data"]
    except (httpx.HTTPError, ValueError, KeyError):
        print("The engine is not running. Start it in another window first.")
        return 1

    ran = datetime.now(UTC) - datetime.fromisoformat(health["started_at"])
    say(
        ran >= timedelta(hours=24),
        f"has run without stopping for {ran.total_seconds() / 3600:.1f} hours",
    )
    for source in health["sources"]:
        fine = source["status"] in ("ok", "off") or source["name"] in ("simbad", "open_meteo")
        note = f" (last error: {source['last_error']} at {source['last_error_at']})"
        say(fine, f"{source['name']}: {source['status']}{note if source['last_error'] else ''}")

    since = datetime.now(UTC) - timedelta(hours=24)
    path = (config.storage.data_dir / "engine.sqlite3").resolve()
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    counts = dict(
        db.execute(
            "SELECT wavelength, count(*) FROM sun_images WHERE fetched_at >= ? GROUP BY wavelength",
            (clock.iso(since),),
        ).fetchall()
    )
    db.close()
    for name in config.sun.wavelengths:
        say(counts.get(name, 0) >= 2, f"{counts.get(name, 0)} new pictures of {name} in 24 hours")

    url = SITE + FlareCollector.paths["flares_week"]
    reply = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    reply.raise_for_status()
    smallest = flare_flux(config.alerts.minimum_flare_class) or 1e-5
    listed = {
        (clock.iso(f.begin_time), f.max_class)
        for f in read_rows(reply.text, Flare)
        if (flare_flux(f.max_class) or 0) >= smallest
    }
    week = clock.iso(datetime.now(UTC) - timedelta(days=8))
    query = {"type": "solar_flare", "since": week, "limit": "500"}
    events = httpx.get(f"{base}/events", params=query, timeout=10).json()["data"]["events"]
    stored = {(e["started_at"], e["details"]["class"]) for e in events}
    missing = sorted(listed - stored)
    size_limit = config.alerts.minimum_flare_class
    held = len(listed) - len(missing)
    say(
        not missing,
        f"NOAA lists {len(listed)} flares of {size_limit} or more this week, and {held} are stored",
    )
    for begin, size in missing:
        print(f"      missing or different: {size} at {begin}")
    if missing:
        print("      A flare in progress can differ for 5 minutes. Try again before worrying.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
