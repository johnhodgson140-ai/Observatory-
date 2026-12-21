"""Settings from config.toml. Every setting has a default, so the file is optional."""

import os
import tomllib
from pathlib import Path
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


class Favourites(Section):
    event_types: list[str] = []
    objects: list[str] = []


class Alerts(Section):
    minimum_flare_class: str = Field("M1.0", pattern=r"^[ABCMX]\d+(\.\d+)?$")
    minimum_kp: float = Field(5, ge=0, le=9)


class Storage(Section):
    data_dir: Path = Path("data")
    max_gb: float = Field(10, gt=0)
    image_days: int = Field(7, ge=1)


class Config(Section):
    location: Location = Location()  # type: ignore[call-arg]
    api: Api = Api()  # type: ignore[call-arg]
    sky: Sky = Sky()  # type: ignore[call-arg]
    sources: Sources = Sources()
    favourites: Favourites = Favourites()
    alerts: Alerts = Alerts()  # type: ignore[call-arg]
    storage: Storage = Storage()  # type: ignore[call-arg]


def load_config(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("OBSERVATORY_CONFIG", "config.toml"))
    if not path.exists():
        return Config()
    with path.open("rb") as handle:
        config = Config.model_validate(tomllib.load(handle))
    if not config.storage.data_dir.is_absolute():
        config.storage.data_dir = path.resolve().parent / config.storage.data_dir
    return config
