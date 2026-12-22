"""The shared contract as code."""

from datetime import UTC, datetime
from typing import Annotated, Any, Generic, Literal, TypeVar

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer

T = TypeVar("T")


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


Time = Annotated[AwareDatetime, PlainSerializer(_utc, return_type=str, when_used="json")]


def _sensible(value: datetime) -> datetime:
    if not 1900 <= value.year <= 2200:
        raise ValueError("the year must be between 1900 and 2200")
    return value


When = Annotated[AwareDatetime, AfterValidator(_sensible)]  # a time somebody asks for
Fraction = Annotated[float, Field(ge=0, le=1)]
Ra = Annotated[float, Field(ge=0, lt=360, description="Right ascension, ICRS, degrees")]
Dec = Annotated[float, Field(ge=-90, le=90, description="Declination, ICRS, degrees")]
Azimuth = Annotated[float, Field(ge=0, lt=360, description="North 0, east 90")]
Lat = Annotated[float, Field(ge=-90, le=90)]
Lon = Annotated[float, Field(ge=-180, le=180, description="Positive east")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Meta(Model):
    generated_at: Time
    source: str | None
    source_url: str | None
    source_time: Time | None = Field(description="Time of the newest source data, if any")
    stale: bool


class Reply(Model, Generic[T]):
    data: T
    meta: Meta


class ErrorBody(Model):
    code: str
    message: str
    suggestions: list[str]


class ErrorReply(Model):
    error: ErrorBody


# ---------------------------------------------------------------- stage 1


class SourceHealth(Model):
    name: str
    title: str
    status: Literal["ok", "waiting", "error", "blocked", "off"]
    last_success: Time | None
    last_error_at: Time | None
    last_error: str | None
    next_check: Time | None


class HealthData(Model):
    version: str
    stage: int
    status: Literal["ok", "degraded"]
    location_set: bool
    started_at: Time
    sources: list[SourceHealth]


class SearchResult(Model):
    name: str = Field(description="Use this in /objects/{name}")
    matched: str = Field(description="The name or alias that matched")
    type: str
    designations: list[str]
    constellation: str | None = Field(description="Three-letter abbreviation")
    magnitude: float | None


class SearchData(Model):
    query: str
    results: list[SearchResult]


class Warning_(Model):
    code: str
    message: str


class Highest(Model):
    time: Time
    altitude: float


class ObjectData(Model):
    name: str
    type: str
    designations: list[str]
    aliases: list[str]
    constellation: str | None
    origin: Literal["built-in", "simbad"]
    time: Time = Field(description="The moment all positions below are for")
    ra: Ra
    dec: Dec
    altitude: float = Field(description="Degrees above the horizon, without refraction")
    azimuth: Azimuth
    distance_au: float | None
    above_horizon: bool
    dark_enough: bool
    observable_now: bool = Field(description="Up, dark enough and not near the Sun")
    visibility: Literal["rises_and_sets", "always_up", "never_rises"]
    next_rise: Time | None
    next_highest: Highest | None
    next_set: Time | None
    sun_altitude: float
    sun_separation: float
    moon_separation: float | None = Field(description="null for the Moon itself")
    moon_illumination: Fraction
    magnitude: float | None = Field(description="Smaller is brighter")
    magnitude_band: str | None
    size_arcmin: float | None
    warnings: list[Warning_]


class DarknessData(Model):
    sunset: Time | None
    sunrise: Time | None
    nautical_dusk: Time | None
    nautical_dawn: Time | None
    astronomical_dusk: Time | None
    astronomical_dawn: Time | None
    dark_from: Time | None = Field(description="null if it never gets dark enough")
    dark_until: Time | None
    dark_sun_altitude: float


class MoonData(Model):
    illumination: Fraction
    phase: str
    next_rise: Time | None
    next_set: Time | None


class TonightObject(Model):
    name: str
    type: str
    designations: list[str]
    constellation: str | None
    ra: Ra
    dec: Dec
    score: Fraction
    reason: str
    best_time: Time
    best_altitude: float
    best_azimuth: Azimuth
    magnitude: float | None
    moon_separation: float | None


class TonightData(Model):
    darkness: DarknessData
    moon: MoonData
    objects: list[TonightObject]
    note: str | None


# ---------------------------------------------------------------- stage 2


class EarthPlace(Model):
    lat: Lat
    lon: Lon
    place: str | None


class SkyPlace(Model):
    ra: Ra
    dec: Dec
    error_radius: float | None


class Event(Model):
    id: str
    domain: Literal["sky", "ocean", "wild"]
    type: str
    title: str
    summary: str
    status: Literal["candidate", "confirmed", "retracted"]
    started_at: Time | None
    peak_at: Time | None
    ended_at: Time | None
    detected_at: Time
    earth: EarthPlace | None
    sky: SkyPlace | None
    excitement: Fraction
    excitement_reasons: list[str]
    favourite: bool
    source: str
    source_url: str | None
    details: dict[str, Any]


class EventsData(Model):
    events: list[Event]
    next_cursor: str | None


class SunImage(Model):
    wavelength: str
    title: str
    image_url: str
    image_time: Time | None = Field(
        description="When the picture was taken. null, because NASA only prints it in the picture"
    )
    published_at: Time | None = Field(description="When the file last changed at NASA")
    fetched_at: Time
    stale: bool
    credit: str


class Xray(Model):
    level: float = Field(description="Watts per square metre, 0.1 to 0.8 nm")
    flare_class: str
    observed_at: Time
    stale: bool


class Kp(Model):
    value: float
    period_start: Time = Field(description="Each value covers the 3 hours from here")
    period_end: Time
    g_scale: int | None = Field(description="Storm level 1 to 5, or null below a storm")
    stale: bool


class FlareBrief(Model):
    flare_class: str
    started_at: Time
    peak_at: Time | None
    ended_at: Time | None
    event_id: str | None = Field(description="null if too small to be an event")


class SunData(Model):
    images: list[SunImage]
    flares: list[FlareBrief] = Field(description="Every size, last 7 days, newest first")
    xray: Xray | None
    kp: Kp | None


# ---------------------------------------------------------------- stage 3


class SatelliteNow(Model):
    norad_id: int = Field(description="Catalogue number. Can have six digits or more")
    name: str
    lat: Lat
    lon: Lon
    altitude_km: float
    speed_km_s: float
    sunlit: bool
    orbit_epoch: Time = Field(description="When the orbit was measured")
    orbit_age_hours: float
    orbit_stale: bool = Field(description="Too old to trust the position")


class SatellitesData(Model):
    group: str
    time: Time
    satellites: list[SatelliteNow]


class TrackPoint(Model):
    time: Time
    lat: Lat
    lon: Lon
    altitude_km: float
    sunlit: bool


class TrackData(Model):
    norad_id: int
    name: str
    orbit_epoch: Time
    orbit_stale: bool
    points: list[TrackPoint]


class PassPoint(Model):
    time: Time
    altitude: float
    azimuth: Azimuth


class SatellitePass(Model):
    start: PassPoint = Field(description="When it can first be seen, not always when it rises")
    highest: PassPoint
    end: PassPoint
    enters_shadow: bool = Field(description="It fades out in mid-sky at the end")
    leaves_shadow: bool = Field(description="It appears in mid-sky at the start")


class PassesData(Model):
    norad_id: int
    name: str
    orbit_epoch: Time
    orbit_stale: bool
    since: Time
    until: Time
    passes: list[SatellitePass]
    note: Literal["orbit_too_high"] | None = Field(
        description="Why passes are never listed for this satellite: it is too high and faint"
    )


# ---------------------------------------------------------------- stage 4


class Approach(Model):
    designation: str
    name: str | None = Field(description="Only a few asteroids have one")
    closest_at: Time
    time_uncertainty_minutes: float | None
    distance_km: float = Field(description="Between the centres of the asteroid and the Earth")
    distance_min_km: float = Field(description="The nearest that fits the measurements (3 sigma)")
    distance_max_km: float
    distance_lunar: float = Field(description="1 is the Moon's average distance, 384,400 km")
    speed_km_s: float
    diameter_min_m: float | None
    diameter_max_m: float | None
    size_source: Literal["measured", "estimated"] | None = Field(
        description="estimated: a rough guess from its brightness"
    )
    event_id: str | None


class ApproachesData(Model):
    since: Time
    until: Time
    approaches: list[Approach]
    note: str


class Site(Model):
    name: str
    place: EarthPlace
    elevation_m: float
    possible: bool = Field(description="High enough and dark there now. Look at the cloud too")
    score: Fraction
    reasons: list[str]
    object_altitude: float
    dark: bool
    cloud_percent: float | None
    cloud_forecast_for: Time | None
    source_url: str = Field(description="Where the position of the observatory comes from")


class SitesData(Model):
    object: str
    time: Time
    sites: list[Site] = Field(description="Best first")
    cloud_fetched_at: Time | None
    cloud_credit: str | None = Field(description="Must be shown with cloud_credit_url")
    cloud_credit_url: str | None
    warnings: list[Warning_]
    note: str


# ---------------------------------------------------------------- stage 5


class Spectrogram(Model):
    id: str
    station: str
    receiver: str = Field(description="Which receiver at the station, such as 01")
    started_at: Time
    ended_at: Time
    frequency_min_mhz: float
    frequency_max_mhz: float
    image_url: str
    source_url: str = Field(description="The original FITS file")
    sun_altitude: float | None = Field(description="Height of the Sun at the station, in degrees")
    burst_check: Literal["burst", "no_burst", "waiting", "too_short", "failed", "off"]
    burst_score: float | None = Field(description="FlareSense's score, 0 to 1. Not a certainty")
    event_ids: list[str]


class RadioReceiver(Model):
    station: str
    receiver: str
    place: EarthPlace | None
    sun_altitude: float | None = Field(description="Now. A station only sees the Sun in daytime")
    newest_at: Time | None = Field(description="End of the newest spectrum held")


class SpectrogramsData(Model):
    since: Time
    spectrograms: list[Spectrogram]
    receivers: list[RadioReceiver]
    burst_threshold: float = Field(description="Scores from here up become events")
    note: str


# ---------------------------------------------------------------- stage 6


class ArchiveImage(Model):
    id: str
    origin: Literal["mine", "archive"]
    object: str
    title: str
    taken_at: Time | None = Field(description="Start. These are never live pictures")
    taken_until: Time | None = Field(description="End, which can be days later for a mosaic")
    telescope: str | None
    instrument: str | None
    filters: str | None
    exposure_seconds: float | None
    colour: bool | None = Field(description="null when not known, as for your own photos")
    credit: str
    licence: str | None
    preview_url: str | None = Field(description="A JPEG, at most 1600 pixels a side")
    source_url: str | None = Field(description="A page about it. null for your own photos")
    file_url: str | None = Field(description="The original FITS file. Can be several GB")


class ArchiveSearch(Model):
    archive: Literal["mast", "eso"]
    title: str
    status: Literal["done", "searching", "failed", "off", "not_searched"]
    searched_at: Time | None
    message: str | None


class ArchiveData(Model):
    object: str
    images: list[ArchiveImage] = Field(description="Yours first, then the archives")
    searches: list[ArchiveSearch] = Field(description="Ask again while any is `searching`")
    note: str


class Photo(Model):
    id: str
    file: str = Field(description="Inside your photo folder")
    object: str | None
    object_from: Literal["you", "folder", "file", "file_name"] | None
    object_text: str | None = Field(description="What the file calls it, in its own words")
    taken_at: Time | None
    taken_from: Literal["file", "file_name"] | None
    telescope: str | None
    instrument: str | None
    filters: str | None
    exposure_seconds: float | None
    credit: str
    licence: str | None
    preview_url: str


class PhotoProblem(Model):
    file: str
    problem: str


class PhotosData(Model):
    photos: list[Photo]
    unreadable: list[PhotoProblem]


class PhotoTag(Model):
    """What you say it is. null for both goes back to what the file says."""

    object: str | None = Field(None, min_length=1, max_length=100)
    telescope: str | None = Field(None, min_length=1, max_length=100)


# ---------------------------------------------------------------- stage 7


class AskRequest(Model):
    question: str = Field(min_length=1, max_length=1000)


class Citation(Model):
    title: str
    event_id: str | None
    url: str | None
    source: str
    status: Literal["candidate", "confirmed", "retracted"] | None = Field(
        description="Of the event. null if it is not about one"
    )


class Statement(Model):
    text: str
    citations: list[int] = Field(description="Places in `citations`, counted from 0")


class AskData(Model):
    question: str
    answer: str = Field(description="All the statements, then anything Jarvis could not answer")
    answered: bool = Field(description="false when the engine has no data to answer from")
    statements: list[Statement]
    citations: list[Citation]
    left_out: int = Field(description="Sentences thrown away because no evidence supported them")
    report_id: str | None = Field(description="Set if a report was asked for. See /reports/{id}")
    model: str


class ReportRequest(Model):
    title: str | None = Field(None, max_length=200)
    since: When
    until: When
    explain: bool = Field(False, description="Add a part written by the AI. Needs Jarvis")


class ReportData(Model):
    id: str
    title: str
    status: Literal["pending", "ready", "failed"]
    created_at: Time
    since: Time
    until: Time
    pdf_url: str | None = Field(description="null until `status` is `ready`")
    message: str | None = Field(description="Why it failed, or why the AI part is missing")


class ReportsData(Model):
    reports: list[ReportData]
