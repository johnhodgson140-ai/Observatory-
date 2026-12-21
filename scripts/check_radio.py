"""Compare the burst detector with e-CALLISTO's published list, on real days.

    uv run python scripts/check_radio.py 2026-12-01 2026-12-17 GLASGOW_01 Australia-ASSA_63

Files are fetched one at a time and kept in data/radio_check, so a second run is quick. A day of
one receiver is 6 to 12 MB. It uses the engine's own reader and detector.
"""

import argparse
import json
import re
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from skyfield.api import load, load_file

from engine.astro.sky import sun_height
from engine.collectors.base import USER_AGENT
from engine.collectors.callisto import (
    HORIZON,
    Burst,
    BurstList,
    BurstListCollector,
    day_folder,
    file_url,
    merge,
    read_bursts,
)
from engine.collectors.flaresense import COMMAND
from engine.radio.spectrum import read_name, read_spectrum

ROOT = Path(__file__).parents[1]
MINUTE = timedelta(minutes=1)
MOST_BYTES = 450_000_000


@dataclass(frozen=True)
class Look:
    """One daytime file and its score."""

    name: str
    station: str
    start: datetime
    end: datetime
    score: float

    def near(self, burst: Burst) -> bool:
        return burst.start <= self.end + MINUTE and burst.end + MINUTE >= self.start - MINUTE


def fetch(client: httpx.Client, days: list[date], receivers: list[str], folder: Path) -> None:
    total = 0
    for day in days:
        for stream in receivers:
            page = client.get(day_folder(day), params={"P": f"{stream[:-3]}_*"})
            page.raise_for_status()
            for name in sorted(set(re.findall(r'href="([\w-]+\.fit\.gz)"', page.text))):
                try:
                    wanted = read_name(name).stream == stream
                except ValueError:
                    continue
                if not wanted or (folder / name).exists():
                    continue
                reply = client.get(file_url(name))
                reply.raise_for_status()
                total += len(reply.content)
                if total > MOST_BYTES:
                    raise SystemExit("That is more than 450 MB. Choose fewer days.")
                (folder / name).write_bytes(reply.content)
                time.sleep(0.4)


def published(client: httpx.Client, days: list[date], folder: Path) -> BurstList:
    lists = []
    for month in sorted({d.replace(day=1) for d in days}):
        path = folder / f"bursts_{month:%Y_%m}.txt"
        if not path.exists():
            reply = client.get(BurstListCollector.url(month))
            reply.raise_for_status()
            path.write_bytes(reply.content)
        lists.append(read_bursts(path.read_text("utf-8", "replace")))
    return merge(lists)


def look(folder: Path, days: list[date], receivers: list[str], model: Path) -> list[Look]:
    eph, ts = load_file(str(ROOT / "data" / "de440s.bsp")), load.timescale(builtin=True)
    known: dict[str, tuple[datetime, datetime]] = {}
    jobs, unreadable, night, short = [], 0, 0, 0
    for path in sorted(folder.glob("*.fit.gz")):
        name = read_name(path.name)
        if name.stream not in receivers or name.start.date() not in days:
            continue
        try:
            s = read_spectrum(path.name, path.read_bytes())
        except ValueError as exc:
            print("unreadable:", path.name, exc)
            unreadable += 1
            continue
        if s.ended_at - s.started_at < timedelta(minutes=10):
            short += 1
            continue
        ends = (s.started_at, s.ended_at)
        if s.lat is None or s.lon is None:
            raise SystemExit(f"{path.name} does not say where it is")
        if all(sun_height(eph, ts, s.lat, s.lon, t) <= HORIZON for t in ends):
            night += 1
            continue
        known[path.name] = ends
        jobs.append(json.dumps({"id": path.name, "name": path.name, "path": str(path)}))
    print(
        f"{len(jobs)} daytime files, {night} at night, {short} too short, {unreadable} unreadable"
    )
    done = subprocess.run(  # noqa: S603
        [*COMMAND, str(model)], input="\n".join(jobs), capture_output=True, text=True, check=True
    )
    looks = []
    for line in done.stdout.splitlines():
        answer = json.loads(line)
        if "score" not in answer:
            print("not judged:", answer)
            continue
        name = read_name(answer["id"])
        looks.append(Look(answer["id"], name.station, *known[answer["id"]], answer["score"]))
    return looks


def compare(looks: list[Look], found: BurstList, threshold: float, show: bool) -> None:
    print(f"\n=== threshold {threshold} ===")
    by_station = defaultdict(list)
    for item in looks:
        by_station[item.station].append(item)
    for station, items in sorted(by_station.items()):
        named = [b for b in found.bursts if station.casefold() in map(str.casefold, b.stations)]
        others = [b for b in found.bursts if b not in named]
        # A burst counts only if this receiver was recording in daylight at the time.
        seen = [(b, [i for i in items if i.near(b)]) for b in named]
        seen = [(b, near) for b, near in seen if near]
        caught = [b for b, near in seen if max(i.score for i in near) >= threshold]
        hits = [i for i in items if i.score >= threshold]
        right = [i for i in hits if any(i.near(b) for b in named)]
        elsewhere = [i for i in hits if i not in right and any(i.near(b) for b in others)]
        wrong = [i for i in hits if i not in right and i not in elsewhere]
        print(f"\n{station}: {len(items)} files, {len(seen)} published bursts")
        print(f"  found {len(caught)}, missed {len(seen) - len(caught)}")
        print(
            f"  {len(hits)} detections: {len(right)} match the list, {len(elsewhere)} match a "
            f"burst listed for other stations only, {len(wrong)} match nothing"
        )
        if show:
            days = sorted({i.start.date() for i in items})
            print("  day         listed  found  detections  match nothing")
            for day in days:
                listed = [b for b, _ in seen if b.start.date() == day]
                print(
                    f"  {day}  {len(listed):6} {sum(b in caught for b in listed):6} "
                    f"{sum(i.start.date() == day for i in hits):11} "
                    f"{sum(i.start.date() == day for i in wrong):14}"
                )
            for burst, near in seen:
                if burst not in caught:
                    best = max(i.score for i in near)
                    kind = f"{burst.kind or '?'}/{burst.intensity or '?'}"
                    print(f"  missed   {burst.start:%d %b %H:%M} type {kind}, best score {best}")
            for i in elsewhere:
                print(f"  elsewhere {i.name} score {i.score}")
            for i in wrong:
                print(f"  nothing  {i.name} score {i.score}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=date.fromisoformat)
    parser.add_argument("last", type=date.fromisoformat)
    parser.add_argument("receivers", nargs="+")
    parser.add_argument("--folder", type=Path, default=ROOT / "data" / "radio_check")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()
    days = [args.first + timedelta(days=n) for n in range((args.last - args.first).days + 1)]
    model = args.model or next((ROOT / "data" / "models").glob("flaresense-*.ckpt"), None)
    if model is None:
        raise SystemExit("Run the engine once with the detector installed, to fetch its model.")
    args.folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30) as client:
        if not args.no_fetch:
            fetch(client, days, args.receivers, args.folder)
        found = published(client, days, args.folder)
    silent = [str(d) for d in days if d not in found.days]
    print(f"{days[0]} to {days[-1]}. Days the list does not cover: {', '.join(silent) or 'none'}")
    looks = look(args.folder, days, args.receivers, model)
    compare(looks, found, 0.426, True)
    compare(looks, found, 0.5, False)


if __name__ == "__main__":
    main()
