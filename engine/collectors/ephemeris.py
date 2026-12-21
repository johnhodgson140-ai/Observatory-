"""JPL's DE440s file: where the Sun, Moon and planets are. Downloaded once and kept."""

import hashlib
import os
from pathlib import Path
from typing import Any

import httpx

from engine.collectors.base import Collector, SourceError, download
from engine.store.db import Database

URL = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp"
SIZE = 32_726_016
SHA256 = "c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2"


class EphemerisCollector(Collector):
    name = "jpl_ephemeris"
    title = "NASA JPL planet positions (DE440s)"

    def __init__(self, db: Database, client: httpx.Client, folder: Path) -> None:
        super().__init__(db, client)
        self.path = folder / "de440s.bsp"

    def fetch(self, request: str = "") -> Path:
        if self.path.exists():
            return self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        download(self.client, URL, max_bytes=SIZE, to_file=part, max_seconds=1800)
        return part

    def parse(self, raw: Any) -> Path:
        path = Path(raw)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != SHA256:
            path.unlink()
            raise SourceError("the ephemeris file is damaged or has changed, so it was discarded")
        if path != self.path:
            os.replace(path, self.path)
        return self.path
