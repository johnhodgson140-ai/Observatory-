"""Rebuild engine/astro/data/observatories.json from JPL Horizons' list of observatories.

    uv run python scripts/build_sites.py LIST.txt

LIST.txt is the reply to https://ssd.jpl.nasa.gov/api/horizons.api?format=text&COMMAND='10'&CENTER='*@399'
Its columns are code, east longitude, distance from the Earth's axis, and distance from the plane
of the equator (km). Names and countries are written by hand here.
"""

import json
import math
import sys
from pathlib import Path

OUT = Path(__file__).parents[1] / "engine" / "astro" / "data" / "observatories.json"
SITES = {
    "T16": ("Mauna Kea Observatories", "Hawaii, USA"),
    "F51": ("Haleakala Observatory", "Hawaii, USA"),
    "695": ("Kitt Peak National Observatory", "Arizona, USA"),
    "G37": ("Lowell Discovery Telescope", "Arizona, USA"),
    "675": ("Palomar Observatory", "California, USA"),
    "705": ("Apache Point Observatory", "New Mexico, USA"),
    "711": ("McDonald Observatory", "Texas, USA"),
    "679": ("San Pedro Mártir Observatory", "Mexico"),
    "309": ("Paranal Observatory", "Chile"),
    "809": ("La Silla Observatory", "Chile"),
    "304": ("Las Campanas Observatory", "Chile"),
    "807": ("Cerro Tololo Observatory", "Chile"),
    "X05": ("Vera C. Rubin Observatory, Cerro Pachón", "Chile"),
    "Z18": ("Roque de los Muchachos Observatory", "La Palma, Spain"),
    "954": ("Teide Observatory", "Tenerife, Spain"),
    "493": ("Calar Alto Observatory", "Spain"),
    "586": ("Pic du Midi Observatory", "France"),
    "511": ("Haute-Provence Observatory", "France"),
    "A84": ("TÜBİTAK National Observatory", "Türkiye"),
    "B31": ("South African Astronomical Observatory, Sutherland", "South Africa"),
    "N51": ("Indian Astronomical Observatory, Hanle", "India"),
    "O44": ("Lijiang Observatory", "China"),
    "327": ("Xinglong Observatory", "China"),
    "344": ("Bohyunsan Observatory", "South Korea"),
    "413": ("Siding Spring Observatory", "Australia"),
    "474": ("Mount John Observatory", "New Zealand"),
}


def geodetic(axis_km: float, plane_km: float) -> tuple[float, float]:
    """Latitude in degrees and height in metres on the WGS84 ellipsoid."""
    a, f = 6378.137, 1 / 298.257223563
    e2 = f * (2 - f)
    lat = math.atan2(plane_km, axis_km * (1 - e2))
    height = 0.0
    for _ in range(10):
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        height = axis_km / math.cos(lat) - n
        lat = math.atan2(plane_km, axis_km * (1 - e2 * n / (n + height)))
    return math.degrees(lat), height * 1000


def main() -> None:
    rows = {}
    for line in Path(sys.argv[1]).read_text("utf-8").splitlines():
        code = line[:10].strip()
        if code in SITES:
            east, axis, plane = (float(v) for v in line[10:].split()[:3])
            lat, height = geodetic(axis, plane)
            rows[code] = {
                "code": code,
                "name": SITES[code][0],
                "place": SITES[code][1],
                "lat": round(lat, 4),
                "lon": round((east + 180) % 360 - 180, 4),
                "elevation_m": round(height),
            }
    missing = set(SITES) - set(rows)
    if missing:
        sys.exit(f"not in the list: {sorted(missing)}")
    ordered = [rows[code] for code in SITES]
    OUT.write_text(json.dumps(ordered, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", len(ordered), "observatories")


if __name__ == "__main__":
    main()
