"""Rebuild the bundled object lists. Only needed if the catalogue is to be changed.

    uv run --with pyongc==1.2.2 --with ephem==4.2.1 python scripts/build_catalogue.py

Deep-sky data: OpenNGC (CC-BY-SA-4.0) through PyOngc. Stars: PyEphem's bright star list,
which is made from the Hipparcos catalogue and the IAU star name list.
"""

import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

import ephem.stars
import pyongc
from skyfield.api import load_constellation_map, position_of_radec

OUT = Path(__file__).parents[1] / "engine" / "astro" / "data"

TYPES = {
    "OCl": "open_cluster", "GCl": "globular_cluster", "Cl+N": "nebula", "G": "galaxy",
    "GPair": "galaxy", "GTrpl": "galaxy", "GGroup": "galaxy_group", "PN": "planetary_nebula",
    "HII": "nebula", "DrkN": "dark_nebula", "EmN": "nebula", "Neb": "nebula", "RfN": "nebula",
    "SNR": "supernova_remnant", "*Ass": "star_group", "**": "double_star", "Other": "other",
}  # fmt: skip
# Plain-English names that OpenNGC lacks or words differently. The first one is displayed.
NAMES = {
    "M1": ["Crab Nebula"], "M42": ["Orion Nebula"], "M45": ["Pleiades", "Seven Sisters"],
    "M44": ["Beehive Cluster", "Praesepe"], "M31": ["Andromeda Galaxy"],
    "M13": ["Hercules Cluster", "Great Hercules Cluster"], "M7": ["Ptolemy's Cluster"],
    "M33": ["Triangulum Galaxy"], "M51": ["Whirlpool Galaxy"], "M8": ["Lagoon Nebula"],
    "M81": ["Bode's Galaxy"], "M82": ["Cigar Galaxy"], "M104": ["Sombrero Galaxy"],
    "M101": ["Pinwheel Galaxy"], "NGC253": ["Sculptor Galaxy"], "NGC4755": ["Jewel Box"],
    "M11": ["Wild Duck Cluster"], "M17": ["Omega Nebula", "Swan Nebula"],
    "M24": ["Sagittarius Star Cloud"], "M76": ["Little Dumbbell Nebula"], "M87": ["Virgo A"],
    "NGC2024": ["Flame Nebula"], "NGC2070": ["Tarantula Nebula"], "NGC5128": ["Centaurus A"],
}  # fmt: skip
STAR_ALIASES = {
    "Rigil Kentaurus": ["Alpha Centauri", "Rigil Kent"], "Polaris": ["North Star", "Pole Star"],
    "Sirius": ["Dog Star"], "Schedar": ["Shedar"],
}  # fmt: skip
# Alternative spellings in the source; the first in each pair is the IAU name.
PREFERRED = {
    "Adhara": "Adara", "Hadar": "Agena", "Albireo": "Albereo", "Alkaid": "Alcaid",
    "Eltanin": "Etamin", "Fomalhaut": "Formalhaut", "Gienah": "Gienah Corvi",
    "Alpheratz": "Sirrah",
}  # fmt: skip


def plain(code: str) -> str:
    """NGC0224 -> NGC224, ESO056-115 stays recognisable."""
    return re.sub(r"^([A-Za-z]+)0+(?=\d)", r"\1", code)


def deep_sky() -> list[dict[str, Any]]:
    path = Path(pyongc.__file__).parent / "ongc.db"
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT * FROM objects WHERE messier != '' OR commonnames != '' "
        "OR name IN ('NGC5866', 'NGC2024') "
        "ORDER BY messier = '', messier, name"
    ).fetchall()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        if r["type"] not in TYPES or r["ra"] is None:
            continue
        codes = [plain(r["name"])]
        if r["messier"]:
            m = f"M{int(r['messier'])}"
            if m in seen:
                continue
            seen.add(m)
            codes.insert(0, m)
        elif r["name"] == "NGC5866":
            codes.insert(0, "M102")
        for prefix, column in (("NGC", "ngc"), ("IC", "ic")):
            codes += [plain(prefix + v.strip()) for v in (r[column] or "").split(",") if v.strip()]
        common = [n for c in codes for n in NAMES.get(c, [])]
        common += [
            re.sub(r"^the ", "", n.strip()) for n in (r["commonnames"] or "").split(",") if n
        ]
        if r["name"] == "IC0434":  # OpenNGC gives this the names of its neighbour, NGC2024
            common = []
        common = list(dict.fromkeys(common))
        entry = {
            "name": common[0] if common else re.sub(r"^([A-Z]+)(?=\d)", r"\1 ", codes[0]),
            "designations": list(dict.fromkeys(codes)),
            "aliases": common[1:],
            "type": TYPES[r["type"]],
            "constellation": re.sub(r"^Se[12]$", "Ser", r["const"] or "") or None,
            "ra": round(math.degrees(r["ra"]), 6),
            "dec": round(math.degrees(r["dec"]), 6),
            "magnitude": r["vmag"] if r["vmag"] is not None else r["bmag"],
            "magnitude_band": "V" if r["vmag"] is not None else "B" if r["bmag"] else None,
            "size_arcmin": r["majax"],
        }
        out.append(entry)
    return out


def stars() -> list[dict[str, Any]]:
    constellation_at = load_constellation_map()
    by_place: dict[tuple[str, str], dict[str, Any]] = {}
    for line in ephem.stars.db.strip().splitlines():
        name, _, ra, dec, mag = line.split(",")[:5]
        hours, pm_ra = ra.split("|")
        degrees, pm_dec = dec.split("|")
        entry = by_place.setdefault(
            (hours, degrees),
            {
                "names": [],
                "type": "star",
                "ra": round(float(hours) * 15, 7),
                "dec": float(degrees),
                "pm_ra": float(pm_ra),
                "pm_dec": float(pm_dec),
                "magnitude": float(mag),
                "magnitude_band": "V",
            },  # fmt: skip
        )
        entry["names"].append(name)
    out = []
    for entry in by_place.values():
        names = sorted(entry.pop("names"), key=lambda n: n not in PREFERRED)
        aliases = names[1:] + STAR_ALIASES.get(names[0], [])
        place = str(constellation_at(position_of_radec(entry["ra"] / 15, entry["dec"])))
        out.append(
            {
                "name": names[0],
                "designations": [],
                "aliases": aliases,
                "constellation": place,
                **entry,
            }
        )
    return sorted(out, key=lambda e: e["magnitude"])


def write(name: str, entries: list[dict[str, Any]]) -> None:
    body = ",\n".join(json.dumps(e, ensure_ascii=False) for e in entries)
    (OUT / name).write_text(f"[\n{body}\n]\n", encoding="utf-8")
    print(name, len(entries))


if __name__ == "__main__":
    write("deep_sky.json", deep_sky())
    write("stars.json", stars())
