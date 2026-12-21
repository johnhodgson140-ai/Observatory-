"""Stage 1's acceptance test: agreement with JPL Horizons and Stellarium.

Horizons (Moon, Jupiter): raw replies from https://ssd.jpl.nasa.gov/api/horizons.api, saved
on 2026-12-21. Its rise and set times are printed to the nearest minute.
Stellarium 23.4 (Sirius, M42): made with fixtures/stellarium/reference.ssc, because Horizons
does not cover stars or nebulae. It is a separate program with its own star catalogues.
"""

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from engine.astro.catalogue import Catalogue, SkyObject
from engine.astro.sky import Sky
from tests.conftest import FIXTURES, fixture_json

DEGREES = 0.1
MINUTES = timedelta(minutes=2)
CATALOGUE = Catalogue()
BODIES = {"301": "Moon", "599": "Jupiter"}


def apart(a1: float, d1: float, a2: float, d2: float) -> float:
    a1, d1, a2, d2 = map(math.radians, (a1, d1, a2, d2))
    h = math.sin((d2 - d1) / 2) ** 2 + math.cos(d1) * math.cos(d2) * math.sin((a2 - a1) / 2) ** 2
    return math.degrees(2 * math.asin(math.sqrt(h)))


def find(name: str) -> SkyObject:
    obj = CATALOGUE.find(name)
    assert obj is not None
    return obj


def rows(name: str) -> list[str]:
    text = (FIXTURES / "horizons" / name).read_text("utf-8")
    return text.split("$$SOE\n")[1].split("$$EOE")[0].splitlines()


def horizons_positions() -> Iterator[tuple[str, str, datetime, list[float]]]:
    for site in ("greenwich", "sydney"):
        for number, name in BODIES.items():
            for row in rows(f"pos_{site}_{number}.txt"):
                at = datetime.strptime(row[1:21], "%Y-%b-%d %H:%M:%S").replace(tzinfo=UTC)
                yield site, name, at, [float(v) for v in row[25:].split()[-6:-2]]


def horizons_events() -> Iterator[tuple[str, str, str, datetime]]:
    for site in ("greenwich", "sydney"):
        for number, name in BODIES.items():
            for day in ("2026-01-15", "2026-03-20", "2026-12-21"):
                for row in rows(f"rts_{site}_{number}_{day}.txt"):
                    at = datetime.strptime(row[1:18], "%Y-%b-%d %H:%M").replace(tzinfo=UTC)
                    kind = row[18:23].strip()[-1]
                    if kind in "rts":
                        yield site, name, kind, at


POSITIONS = list(horizons_positions())
EVENTS = list(horizons_events())
STARS = fixture_json("stellarium/stars.json")["values"]


def test_enough_references() -> None:
    assert len(POSITIONS) == 12 and len(STARS) == 12
    assert len(EVENTS) >= 12 * 5


@pytest.mark.parametrize(("site", "name", "at", "want"), POSITIONS)
def test_position_matches_horizons(
    skies: dict[str, Sky], site: str, name: str, at: datetime, want: list[float]
) -> None:
    got = skies[site].position(find(name), at)
    ra, dec, az, alt = want
    assert apart(got.ra, got.dec, ra, dec) < DEGREES
    assert apart(got.azimuth, got.altitude, az, alt) < DEGREES


@pytest.mark.parametrize("ref", STARS, ids=lambda r: f"{r['site']}-{r['object']}-{r['time'][:10]}")
def test_position_matches_stellarium(skies: dict[str, Sky], ref: dict[str, object]) -> None:
    at = datetime.fromisoformat(str(ref["time"]))
    got = skies[str(ref["site"])].position(find(str(ref["object"])), at)
    value = {k: float(str(ref[k])) for k in ("ra", "dec", "azimuth", "altitude")}
    assert apart(got.ra, got.dec, value["ra"], value["dec"]) < DEGREES
    assert apart(got.azimuth, got.altitude, value["azimuth"], value["altitude"]) < DEGREES


def check(sky: Sky, name: str, kind: str, want: datetime) -> None:
    search = {"r": sky.next_rise, "t": sky.next_highest, "s": sky.next_set}[kind]
    got = search(find(name), want - timedelta(hours=1))
    assert got is not None
    assert abs(got - want) <= MINUTES, f"off by {got - want}"


@pytest.mark.parametrize(("site", "name", "kind", "want"), EVENTS)
def test_rise_and_set_match_horizons(
    skies: dict[str, Sky], site: str, name: str, kind: str, want: datetime
) -> None:
    check(skies[site], name, kind, want)


@pytest.mark.parametrize("ref", STARS, ids=lambda r: f"{r['site']}-{r['object']}-{r['time'][:10]}")
def test_rise_and_set_match_stellarium(skies: dict[str, Sky], ref: dict[str, object]) -> None:
    midnight = datetime.fromisoformat(str(ref["time"])).replace(hour=0, minute=0)
    for kind, key in (("r", "rise_hours"), ("t", "transit_hours"), ("s", "set_hours")):
        want = midnight + timedelta(hours=float(str(ref[key])))
        check(skies[str(ref["site"])], str(ref["object"]), kind, want)
