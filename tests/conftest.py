import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from engine.astro.sky import Sky
from engine.collectors.ephemeris import EphemerisCollector
from engine.config import Config
from engine.store.db import Database

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
SITES = {"greenwich": (51.4769, 0.0005, 46.0), "sydney": (-33.8688, 151.2093, 30.0)}


def make_config(site: str | None, folder: Path, **extra: Any) -> Config:
    data: dict[str, Any] = {
        "storage": {"data_dir": folder / "data"},
        "photos": {"folder": folder / "my_photos"},
        **extra,
    }
    if site:
        lat, lon, height = SITES[site]
        data["location"] = {"latitude": lat, "longitude": lon, "elevation_m": height}
    return Config.model_validate(data)


@pytest.fixture(scope="session")
def ephemeris(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The real JPL file, kept in data/. Downloaded once if it is not there."""
    db = Database(tmp_path_factory.mktemp("eph") / "test.sqlite3")
    with httpx.Client() as client:
        path: Path = EphemerisCollector(db, client, ROOT / "data").collect()
    return path


@pytest.fixture(scope="session")
def skies(ephemeris: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Sky]:
    folder = tmp_path_factory.mktemp("sky")
    return {site: Sky(ephemeris, make_config(site, folder)) for site in SITES}


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.sqlite3")
    yield database
    database.close()


def fixture_json(path: str) -> Any:
    return json.loads((FIXTURES / path).read_text("utf-8"))
