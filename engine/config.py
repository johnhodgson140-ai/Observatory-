"""Settings from config.toml. Every setting has a default, so the file is optional."""

import os
import re
import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Section(BaseModel):
    # A misspelt setting is an error, not something silently ignored.
    model_config = ConfigDict(extra="forbid")


class Location(Section):
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    elevation_m: float = Field(0, ge=-500, le=9000)
    time_zone: str = "Europe/London"

    @field_validator("time_zone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone '{value}'") from exc
        return value

    @model_validator(mode="after")
    def both_or_neither(self) -> "Location":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("set both latitude and longitude, or neither")
        return self

    @property
    def is_set(self) -> bool:
        return self.latitude is not None and self.longitude is not None


class Api(Section):
    port: int = Field(8787, ge=1024, le=65535)
    allowed_origins: list[str] = []

    @field_validator("allowed_origins")
    @classmethod
    def exact_origins(cls, value: list[str]) -> list[str]:
        for origin in value:
            parts = urlsplit(origin)
            if "*" in origin or parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"'{origin}' must be an exact address like http://localhost:5173")
            if parts.path or parts.query:
                raise ValueError(f"'{origin}' must not have anything after the port number")
        return value


class Sky(Section):
    dark_sun_altitude: float = Field(-12, ge=-18, le=0)
    sun_warning_degrees: float = Field(20, ge=10, le=90)
    minimum_altitude: float = Field(15, ge=0, le=60)
    faintest_magnitude: float = Field(10, ge=1, le=20)
    tonight_limit: int = Field(20, ge=1, le=100)
    tonight_max_stars: int = Field(5, ge=0, le=100)


class Sources(Section):
    simbad: bool = True
    sdo: bool = True
    noaa: bool = True
    celestrak: bool = True
    jpl: bool = True
    gcn: bool = True
    open_meteo: bool = True
    callisto: bool = True
    flaresense: bool = True
    mast: bool = True
    eso: bool = True
    contact: str = Field("", max_length=100, pattern=r"^[ -~]*$")


SUN_IMAGES = {
    "0094", "0131", "0171", "0193", "0211", "0304", "0335", "1600", "1700",
    "hmib", "hmibc", "hmii", "hmiic", "hmiif", "hmid",
}  # fmt: skip


class Sun(Section):
    wavelengths: list[str] = ["0171", "0193", "0304", "hmiic"]
    image_size: Literal[512, 1024, 2048, 4096] = 1024

    @field_validator("wavelengths")
    @classmethod
    def known(cls, value: list[str]) -> list[str]:
        value = list(dict.fromkeys(v.lower() for v in value))
        if unknown := set(value) - SUN_IMAGES:
            raise ValueError(f"unknown: {sorted(unknown)}. Choose from {sorted(SUN_IMAGES)}")
        return value


class SatelliteSettings(Section):
    groups: list[str] = ["stations", "visual", "weather"]
    minimum_altitude: float = Field(10, ge=0, le=80)
    dark_sun_altitude: float = Field(-6, ge=-18, le=0)

    @field_validator("groups")
    @classmethod
    def plain_names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.fullmatch(r"[a-z0-9-]{1,30}", name):
                raise ValueError(f"'{name}' is not a CelesTrak group name, such as weather")
        return list(dict.fromkeys(value))


class RadioSettings(Section):
    receivers: list[str] = ["GLASGOW_01", "Australia-ASSA_63"]

    @field_validator("receivers")
    @classmethod
    def station_and_number(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.fullmatch(r"[A-Za-z0-9-]{2,40}_\d{2}", name):
                raise ValueError(f"'{name}' must be a station and receiver, such as GLASGOW_01")
        if len(value) > 6:
            raise ValueError("choose 6 receivers at most, to be fair to e-CALLISTO's server")
        return list(dict.fromkeys(value))


class Photos(Section):
    enabled: bool = True
    folder: Path = Path("my_photos")


class JarvisSettings(Section):
    enabled: bool = False  # it sends questions and answers to OpenAI, so it has to be asked for
    program: str = Field("codex", min_length=1, max_length=300)
    model: str = Field("gpt-6.2-sol", pattern=r"^[a-z0-9.-]{1,60}$")
    effort: Literal["low", "medium", "high"] = "medium"
    second_check: bool = True
    max_seconds: int = Field(180, ge=20, le=600)


class Scoring(Section):
    strength: float = Field(0.5, ge=0)
    rarity: float = Field(0.3, ge=0)
    relevance: float = Field(0.2, ge=0)
    candidate_factor: float = Field(0.6, ge=0, le=1)
    history_needed: int = Field(20, ge=1)

    @model_validator(mode="after")
    def something_counts(self) -> "Scoring":
        if self.strength <= 0:
            raise ValueError("strength must be more than 0")
        return self


class Favourites(Section):
    event_types: list[str] = []
    objects: list[str] = []


class Alerts(Section):
    minimum_flare_class: str = Field("M1.0", pattern=r"^[ABCMX]\d+(\.\d+)?$")
    minimum_kp: float = Field(5, ge=0, le=9)
    maximum_asteroid_distance: float = Field(1, ge=0, le=19)
    minimum_radio_score: float = Field(0.426, gt=0, lt=1)
    cosmic: list[Literal["gravitational_waves", "neutrinos", "x_rays", "supernovae"]] = [
        "gravitational_waves",
        "neutrinos",
        "x_rays",
        "supernovae",
    ]


class Storage(Section):
    data_dir: Path = Path("data")
    max_gb: float = Field(10, gt=0)
    image_days: int = Field(7, ge=1)
    radio_max_gb: float = Field(2, gt=0)
    radio_days: int = Field(30, ge=2)
    archive_max_gb: float = Field(1, gt=0)


class Config(Section):
    location: Location = Location()  # type: ignore[call-arg]
    api: Api = Api()  # type: ignore[call-arg]
    sky: Sky = Sky()  # type: ignore[call-arg]
    sources: Sources = Sources()  # type: ignore[call-arg]
    favourites: Favourites = Favourites()
    alerts: Alerts = Alerts()  # type: ignore[call-arg]
    sun: Sun = Sun()
    satellites: SatelliteSettings = SatelliteSettings()  # type: ignore[call-arg]
    radio: RadioSettings = RadioSettings()
    photos: Photos = Photos()
    jarvis: JarvisSettings = JarvisSettings()  # type: ignore[call-arg]
    scoring: Scoring = Scoring()  # type: ignore[call-arg]
    storage: Storage = Storage()  # type: ignore[call-arg]

    @model_validator(mode="after")
    def separate_folders(self) -> "Config":
        data, photos = self.storage.data_dir.resolve(), self.photos.folder.resolve()
        if data == photos or data in photos.parents or photos in data.parents:
            raise ValueError("the photo folder and data_dir must not be inside one another")
        return self


def load_config(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("OBSERVATORY_CONFIG", "config.toml"))
    if not path.exists():
        return Config()
    with path.open("rb") as handle:
        config = Config.model_validate(tomllib.load(handle))
    home = path.resolve().parent
    config.storage.data_dir = home / config.storage.data_dir  # a full path stays as it is
    config.photos.folder = home / config.photos.folder
    return config
