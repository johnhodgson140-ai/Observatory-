import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from engine.astro.catalogue import Catalogue
from engine.astro.sky import Sky
from engine.config import Config, load_config
from engine.service import plan_tonight
from tests.conftest import ROOT

CATALOGUE = Catalogue()
WINTER = datetime(2026, 12, 21, 21, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("Orion Nebula", "Orion Nebula"),
        ("the orion nebula", "Orion Nebula"),
        ("M42", "Orion Nebula"),
        ("M 42", "Orion Nebula"),
        ("m042", "Orion Nebula"),
        ("Messier 42", "Orion Nebula"),
        ("NGC 1976", "Orion Nebula"),
        ("ngc0224", "Andromeda Galaxy"),
        ("Bode's Galaxy", "Bode's Galaxy"),
        ("bodes galaxy", "Bode's Galaxy"),
        ("North Star", "Polaris"),
        ("jupiter", "Jupiter"),
    ],
)
def test_names_people_type(typed: str, name: str) -> None:
    found = CATALOGUE.find(typed)
    assert found and found.name == name


def test_every_messier_object_is_there() -> None:
    for number in range(1, 111):
        found = CATALOGUE.find(f"M{number}")
        assert found and f"M{number}" in found.designations


def test_catalogue_values_are_sane() -> None:
    names = [o.name for o in CATALOGUE.objects]
    assert len(names) > 300
    for obj in CATALOGUE.objects:
        if obj.body is None:
            assert obj.ra is not None and 0 <= obj.ra < 360
            assert obj.dec is not None and -90 <= obj.dec <= 90
            assert obj.constellation is None or re.fullmatch(r"[A-Z][A-Za-z]{2}", obj.constellation)


def test_search_and_suggestions() -> None:
    assert CATALOGUE.search("m4", 10)[0][0].designations[0] == "M4"
    assert CATALOGUE.search("jup", 5)[0][0].name == "Jupiter"
    assert CATALOGUE.search("  ", 5) == []
    assert CATALOGUE.suggest("Jupitr") == ["Jupiter"]


def test_never_sets_and_never_rises(skies: dict[str, Sky]) -> None:
    for site, up, down in (("greenwich", "Polaris", "Acrux"), ("sydney", "Acrux", "Polaris")):
        for name, pattern in ((up, "always_up"), (down, "never_rises")):
            obj = CATALOGUE.find(name)
            assert obj
            report = skies[site].report(obj, WINTER)
            assert report.pattern == pattern
            assert report.next_rise is None and report.next_set is None
            assert report.next_highest is not None


def test_warning_near_the_sun(skies: dict[str, Sky]) -> None:
    sun, sirius, mercury = (CATALOGUE.find(n) for n in ("Sun", "Sirius", "Mercury"))
    assert sun and sirius and mercury
    sky = skies["greenwich"]
    noon = datetime(2026, 6, 21, 12, tzinfo=UTC)
    assert sky.report(sun, noon).near_sun
    assert not sky.report(sirius, WINTER).near_sun
    near = [sky.report(mercury, noon + timedelta(days=d)) for d in range(0, 120, 10)]
    assert any(r.near_sun for r in near) and not all(r.near_sun for r in near)
    assert all(r.near_sun == (r.sun_separation < 20) for r in near)


def test_tonight_only_lists_what_can_be_seen(skies: dict[str, Sky]) -> None:
    for sky in skies.values():
        plan = plan_tonight(sky, CATALOGUE, WINTER)
        dark = plan.darkness
        assert dark.dark_from and dark.dark_until and plan.objects
        assert dark.dark_until > WINTER
        scores = [o.score for o in plan.objects]
        assert scores == sorted(scores, reverse=True) and len(scores) <= 20
        assert sum(o.type == "star" for o in plan.objects) <= 5
        for o in plan.objects:
            assert o.best_altitude >= 15 and o.reason and o.name != "Sun"
            assert max(dark.dark_from, WINTER) <= o.best_time <= dark.dark_until


def test_tonight_during_the_day_and_after_midnight(skies: dict[str, Sky]) -> None:
    sky = skies["greenwich"]
    by_day = plan_tonight(sky, CATALOGUE, datetime(2026, 12, 21, 10, tzinfo=UTC)).darkness
    late = plan_tonight(sky, CATALOGUE, datetime(2026, 12, 22, 3, tzinfo=UTC)).darkness
    for dark in (by_day, late):
        assert dark.dark_from and dark.dark_from.date() == datetime(2026, 12, 21).date()


@pytest.mark.parametrize("latitude", [58.0, 69.6])
def test_summer_nights_that_never_get_dark(ephemeris: Path, latitude: float) -> None:
    config = Config.model_validate({"location": {"latitude": latitude, "longitude": -4.0}})
    at = datetime(2026, 6, 21, 22, tzinfo=UTC)
    plan = plan_tonight(Sky(ephemeris, config), CATALOGUE, at)
    assert plan.darkness.dark_from is None and plan.objects == [] and plan.note


def test_polar_night(ephemeris: Path) -> None:
    config = Config.model_validate({"location": {"latitude": 85.0, "longitude": 0.0}})
    plan = plan_tonight(Sky(ephemeris, config), CATALOGUE, WINTER)
    assert plan.darkness.dark_from and plan.objects


def test_example_config_is_valid_and_has_no_location() -> None:
    config = load_config(ROOT / "config.example.toml")
    assert not config.location.is_set
    # Folders are worked out from where the file is, so they differ.
    folders: Any = {"storage": True, "photos": {"folder"}}
    assert config.model_dump(exclude=folders) == Config().model_dump(exclude=folders)
    assert config.photos.folder == ROOT / "my_photos"


@pytest.mark.parametrize(
    "bad",
    [
        {"location": {"latitude": 51.0}},
        {"location": {"latitude": 95.0, "longitude": 0.0}},
        {"location": {"time_zone": "Europe/Lundon"}},
        {"location": {"lattitude": 51.0}},
        {"api": {"allowed_origins": ["*"]}},
        {"api": {"allowed_origins": ["http://localhost:5173/atlas"]}},
    ],
)
def test_config_mistakes_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Config.model_validate(bad)
