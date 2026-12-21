"""The built-in object list, and matching names the way people type them."""

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

# Solar System bodies: name, type, and the body number in the JPL file.
SOLAR_SYSTEM = [
    ("Sun", "star", 10), ("Moon", "moon", 301), ("Mercury", "planet", 199),
    ("Venus", "planet", 299), ("Mars", "planet", 4), ("Jupiter", "planet", 5),
    ("Saturn", "planet", 6), ("Uranus", "planet", 7), ("Neptune", "planet", 8),
    ("Pluto", "dwarf_planet", 9),
]  # fmt: skip


@dataclass(frozen=True)
class SkyObject:
    name: str
    type: str
    designations: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    constellation: str | None = None
    magnitude: float | None = None
    magnitude_band: str | None = None
    size_arcmin: float | None = None
    body: int | None = None  # Solar System only
    ra: float | None = None  # everything else, ICRS degrees at epoch J2000
    dec: float | None = None
    pm_ra: float = 0.0  # milliarcseconds a year, already multiplied by cos(dec)
    pm_dec: float = 0.0
    origin: str = field(default="built-in", compare=False)


def normalise(name: str) -> str:
    """'M 42', 'm42' and 'Messier 42' become the same text."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    text = re.sub(r"['`.]", "", text)
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
    text = re.sub(r"^the ", "", text)
    text = re.sub(r"^messier (?=\d)", "m", text)
    text = re.sub(r"^caldwell (?=\d)", "c", text)
    return re.sub(r"^([a-z]+) ?0*(?=\d)", r"\1", text)


class Catalogue:
    def __init__(self) -> None:
        self.objects = [SkyObject(name=n, type=t, body=b) for n, t, b in SOLAR_SYSTEM]
        for file in ("stars.json", "deep_sky.json"):
            text = (resources.files("engine.astro") / "data" / file).read_text("utf-8")
            entries: list[dict[str, Any]] = json.loads(text)
            for entry in entries:
                entry["designations"] = tuple(entry["designations"])
                entry["aliases"] = tuple(entry["aliases"])
                self.objects.append(SkyObject(**entry))
        self._index: dict[str, SkyObject] = {}
        self._labels: dict[str, str] = {}
        for obj in self.objects:
            for label in (obj.name, *obj.designations, *obj.aliases):
                key = normalise(label)
                if key not in self._index:
                    self._index[key] = obj
                    self._labels[key] = label

    def find(self, name: str) -> SkyObject | None:
        return self._index.get(normalise(name))

    def search(self, text: str, limit: int) -> list[tuple[SkyObject, str]]:
        """Objects with the label that matched. Exact first, then prefixes, then anywhere."""
        wanted = normalise(text)
        if not wanted:
            return []
        ranked: dict[str, tuple[tuple[int, float, int], SkyObject, str]] = {}
        for key, obj in self._index.items():
            if key == wanted:
                place = 0
            elif key.startswith(wanted):
                place = 1
            elif f" {wanted}" in key:
                place = 2
            elif len(wanted) >= 3 and wanted in key:
                place = 3
            else:
                continue
            bright = -30.0 if obj.body else 99.0 if obj.magnitude is None else obj.magnitude
            rank = (place, bright, len(key))
            if obj.name not in ranked or rank < ranked[obj.name][0]:
                ranked[obj.name] = (rank, obj, self._labels[key])
        best = sorted(ranked.values(), key=lambda item: item[0])[:limit]
        return [(obj, label) for _, obj, label in best]

    def suggest(self, name: str, cutoff: float = 0.7) -> list[str]:
        close = difflib.get_close_matches(normalise(name), self._index, n=5, cutoff=cutoff)
        return list(dict.fromkeys(self._index[key].name for key in close))
