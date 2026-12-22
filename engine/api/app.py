"""The web side: routes, error shapes and access rules. No user interface."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import AwareDatetime
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from engine import __version__, clock
from engine.api import models as m
from engine.api.stream import stream
from engine.errors import ApiError
from engine.events.log import BadCursor
from engine.service import Engine, calculated

log = logging.getLogger(__name__)
PREFIX = "/api/v1"
ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": m.ErrorReply, "description": "Bad request"},
    404: {"model": m.ErrorReply, "description": "Not found"},
    503: {"model": m.ErrorReply, "description": "Not available and nothing is cached"},
}
Name = Annotated[str, Path(min_length=1, max_length=64)]


def error(status: int, code: str, message: str, suggestions: list[str] | None = None) -> Any:
    body = {"code": code, "message": message, "suggestions": suggestions or []}
    return JSONResponse({"error": body}, status_code=status)


def only_json(content_type: Annotated[str, Header(include_in_schema=False)] = "") -> None:
    """Other web pages can send plain forms without asking first, but not JSON."""
    if content_type.split(";")[0].strip().lower() != "application/json":
        raise ApiError(400, "bad_request", "Send JSON, with Content-Type: application/json.")


def stage_one(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 1: the sky"])

    @r.get("/health")
    def health() -> m.Reply[m.HealthData]:
        """Engine version and the state of each data source."""
        meta = m.Meta(
            generated_at=clock.now(),
            source="Observatory engine",
            source_url=None,
            source_time=None,
            stale=False,
        )
        return m.Reply(data=engine.health(), meta=meta)

    @r.get("/objects/search")
    def search(
        q: Annotated[str, Query(min_length=1, max_length=64)],
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ) -> m.Reply[m.SearchData]:
        """Names in the built-in list, for a search box. Works without a location."""
        meta = m.Meta(
            generated_at=clock.now(),
            source="Built-in list: OpenNGC, Hipparcos and IAU star names",
            source_url="https://github.com/mattiaverga/OpenNGC",
            source_time=None,
            stale=False,
        )
        return m.Reply(data=engine.search(q, limit), meta=meta)

    @r.get("/objects/{name}")
    def describe_object(name: Name) -> m.Reply[m.ObjectData]:
        """Where an object is now, and when it rises, is highest and sets."""
        data = engine.object(name)
        return m.Reply(data=data, meta=calculated(simbad=data.origin == "simbad"))

    @r.get("/sky/tonight")
    def sky_tonight() -> m.Reply[m.TonightData]:
        """Darkness, the Moon and the best objects, for tonight or the night in progress."""
        return m.Reply(data=engine.tonight(), meta=calculated())

    return r


def stage_two(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 2: the live Sun"])

    @r.get("/sun")
    def sun() -> m.Reply[m.SunData]:
        """Latest pictures, recent flares, X-ray level and Kp index."""
        data, newest = engine.sun()
        parts = [*data.images, data.xray, data.kp]
        meta = m.Meta(
            generated_at=clock.now(),
            source="NASA SDO and NOAA SWPC",
            source_url="https://www.spaceweather.gov/",
            source_time=newest,
            stale=any(p is not None and p.stale for p in parts) or engine.flares.is_late(),
        )
        return m.Reply(data=data, meta=meta)

    @r.get(
        "/sun/image/{wavelength}",
        response_class=FileResponse,
        responses={200: {"description": "The picture", "content": {"image/jpeg": {}}}},
    )
    def sun_image(wavelength: Annotated[str, Path(max_length=10)], request: Request) -> Response:
        """The newest picture held. Its ETag only changes when the picture does."""
        image = engine.sun_image(wavelength)
        headers = {"ETag": f'"{image.sha256[:32]}"', "Cache-Control": "no-cache"}
        if headers["ETag"] in request.headers.get("If-None-Match", ""):
            return Response(status_code=304, headers=headers)
        return FileResponse(image.path, media_type="image/jpeg", headers=headers)

    def log_meta(newest: datetime | None) -> m.Meta:
        return m.Meta(
            generated_at=clock.now(),
            source="Observatory event log",
            source_url=None,
            source_time=newest,
            stale=engine.events_stale(),
        )

    @r.get("/events")
    def events(
        since: AwareDatetime | None = None,
        until: AwareDatetime | None = None,
        type: Annotated[
            str | None, Query(max_length=200, description="One or more, with commas")
        ] = None,
        status: Literal["candidate", "confirmed", "retracted"] | None = None,
        favourite: bool | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
    ) -> m.Reply[m.EventsData]:
        """Events, newest first by when they happened. Pass `next_cursor` back for more."""
        types = [t.strip() for t in (type or "").split(",") if t.strip()]
        try:
            found, more = engine.events.page(
                since=since, until=until, types=types, status=status,
                favourite=favourite, limit=limit, cursor=cursor,
            )  # fmt: skip
        except BadCursor as exc:
            raise ApiError(400, "bad_request", str(exc)) from exc
        newest = max((e.detected_at for e in found), default=None)
        return m.Reply(data=m.EventsData(events=found, next_cursor=more), meta=log_meta(newest))

    @r.get("/events/{id}")
    def event(id: Annotated[str, Path(max_length=64)]) -> m.Reply[m.Event]:
        """One event."""
        found = engine.events.get(id)
        if found is None:
            raise ApiError(404, "event_not_found", f"There is no event '{id}'.")
        return m.Reply(data=found, meta=log_meta(found.detected_at))

    @r.get(
        "/stream",
        response_class=StreamingResponse,
        responses={200: {"description": "Live changes", "content": {"text/event-stream": {}}}},
    )
    def live(last_event_id: Annotated[str | None, Header()] = None) -> StreamingResponse:
        """`event.created`, `event.updated`, `source.status` and `heartbeat`, as they happen."""
        text = (last_event_id or "").strip()
        last = int(text) if text.isdecimal() and len(text) < 19 else None
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return StreamingResponse(
            stream(engine, last), media_type="text/event-stream", headers=headers
        )

    return r


def stage_three(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 3: satellites"])
    Norad = Annotated[int, Path(ge=1, le=999_999_999)]

    def orbit_meta(epoch: datetime | None, stale: bool) -> m.Meta:
        return m.Meta(
            generated_at=clock.now(),
            source="Engine calculation using CelesTrak orbits",
            source_url="https://celestrak.org/",
            source_time=epoch,
            stale=stale or engine.celestrak.is_late(),
        )

    @r.get("/satellites")
    def satellites(
        group: Annotated[str, Query(max_length=30)] = "stations",
    ) -> m.Reply[m.SatellitesData]:
        """Where each satellite in a group is now. Works without a location."""
        data, newest = engine.satellites(group)
        old = bool(data.satellites) and all(s.orbit_stale for s in data.satellites)
        return m.Reply(data=data, meta=orbit_meta(newest, old))

    @r.get("/satellites/{norad_id}/track")
    def track(
        norad_id: Norad, minutes: Annotated[int, Query(ge=1, le=1440)] = 90
    ) -> m.Reply[m.TrackData]:
        """The path over the ground from now on. Works without a location."""
        data = engine.track(norad_id, minutes)
        return m.Reply(data=data, meta=orbit_meta(data.orbit_epoch, data.orbit_stale))

    @r.get("/satellites/{norad_id}/passes")
    def passes(
        norad_id: Norad, days: Annotated[int, Query(ge=1, le=10)] = 3
    ) -> m.Reply[m.PassesData]:
        """Passes that could be seen from my location: sunlit, in a dark sky, and high enough."""
        data = engine.passes(norad_id, days)
        return m.Reply(data=data, meta=orbit_meta(data.orbit_epoch, data.orbit_stale))

    return r


def stage_four(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 4: asteroids and observing sites"])

    @r.get("/asteroids/approaches")
    def approaches(
        days: Annotated[int, Query(ge=1, le=60)] = 7,
    ) -> m.Reply[m.ApproachesData]:
        """Asteroids passing within 0.05 au (19 Moon distances), soonest first."""
        data = engine.approaches(days)
        meta = m.Meta(
            generated_at=clock.now(),
            source="NASA JPL CNEOS",
            source_url="https://cneos.jpl.nasa.gov/ca/",
            source_time=None,
            stale=engine.asteroids.is_late(),
        )
        return m.Reply(data=data, meta=meta)

    @r.get("/sites/best")
    def sites(object: Annotated[str, Query(min_length=1, max_length=100)]) -> m.Reply[m.SitesData]:
        """Big observatories ranked by height, darkness and forecast cloud, right now."""
        data = engine.best_sites(object)
        source = "Engine calculation using NASA JPL DE440s"
        if data.cloud_credit:
            source += " and Open-Meteo's cloud forecast"
        meta = m.Meta(
            generated_at=clock.now(),
            source=source,
            source_url=data.cloud_credit_url or "https://ssd.jpl.nasa.gov/planets/eph_export.html",
            source_time=None,
            stale=data.cloud_fetched_at is not None
            and clock.now() - data.cloud_fetched_at > timedelta(hours=12),
        )
        return m.Reply(data=data, meta=meta)

    return r


def stage_five(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 5: solar radio"])

    @r.get("/radio/spectrograms")
    def spectrograms(
        station: Annotated[
            str | None, Query(max_length=50, description="Such as GLASGOW or GLASGOW_01")
        ] = None,
        since: AwareDatetime | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> m.Reply[m.SpectrogramsData]:
        """Spectra held, newest first. The last 24 hours unless `since` is given."""
        data = engine.spectrograms(station, since, limit)
        meta = m.Meta(
            generated_at=clock.now(),
            source="e-CALLISTO, Institute for Data Science FHNW Brugg/Windisch, Switzerland",
            source_url="https://www.e-callisto.org/",
            source_time=max((s.ended_at for s in data.spectrograms), default=None),
            stale=engine.radio.is_late(),
        )
        return m.Reply(data=data, meta=meta)

    @r.get(
        "/radio/spectrograms/{id}/image",
        response_class=FileResponse,
        responses={200: {"description": "The picture", "content": {"image/png": {}}}},
    )
    def image(id: Annotated[str, Path(max_length=64)]) -> Response:
        """A PNG with time and frequency axes. It never changes, so it can be kept."""
        headers = {"Cache-Control": "private, max-age=86400"}
        path = engine.spectrogram_image(id)
        return FileResponse(path, media_type="image/png", headers=headers)

    return r


def stage_six(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 6: archives and my photos"])

    def meta(source: str, late: bool) -> m.Meta:
        return m.Meta(
            generated_at=clock.now(), source=source, source_url=None, source_time=None, stale=late
        )

    @r.get("/archive/images")
    def images(
        object: Annotated[str, Query(min_length=1, max_length=100)],
    ) -> m.Reply[m.ArchiveData]:
        """Answers at once. A first search goes on in the background for up to a minute or two."""
        data = engine.archive_images(object)
        late = any(s.status == "failed" for s in data.searches)
        return m.Reply(data=data, meta=meta("My photos, MAST and ESO", late))

    @r.get(
        "/archive/images/{id}/preview",
        response_class=FileResponse,
        responses={200: {"description": "The picture", "content": {"image/jpeg": {}}}},
    )
    def preview(id: Annotated[str, Path(max_length=64)]) -> Response:
        """A small copy, of an archive image or of your own photo."""
        headers = {"Cache-Control": "private, max-age=86400"}
        return FileResponse(engine.image_preview(id), media_type="image/jpeg", headers=headers)

    @r.get("/archive/photos")
    def photos(untagged: bool = False) -> m.Reply[m.PhotosData]:
        """Your own photos, newest first. `untagged` gives those with no known object."""
        data = engine.my_photos(untagged)
        return m.Reply(data=data, meta=meta("My photos", engine.photos.is_late()))

    @r.post("/archive/photos/{id}/tag", dependencies=[Depends(only_json)])
    def tag(
        id: Annotated[str, Path(max_length=64)],
        body: m.PhotoTag,
    ) -> m.Reply[m.Photo]:
        """Say what a photo shows. The file itself is not touched."""
        return m.Reply(data=engine.tag_photo(id, body), meta=meta("My photos", False))

    return r


def stage_seven(engine: Engine) -> APIRouter:
    r = APIRouter(responses=ERRORS, tags=["Stage 7: Jarvis and reports"])

    def meta(source: str) -> m.Meta:
        return m.Meta(
            generated_at=clock.now(), source=source, source_url=None, source_time=None,
            stale=engine.events_stale(),
        )  # fmt: skip

    @r.post("/jarvis/ask", dependencies=[Depends(only_json)])
    def ask(body: m.AskRequest) -> m.Reply[m.AskData]:
        """An answer built only from engine data. Takes from about 10 seconds to a few minutes."""
        return m.Reply(data=engine.jarvis.ask(body.question), meta=meta("Engine data, told by AI"))

    @r.post("/reports", dependencies=[Depends(only_json)])
    def make_report(body: m.ReportRequest) -> m.Reply[m.ReportData]:
        """Starts making a PDF. Ask for it by its ID until `status` is `ready`."""
        data = engine.reports.create(body.title, body.since, body.until, explain=body.explain)
        return m.Reply(data=data, meta=meta("Observatory event log"))

    @r.get("/reports")
    def reports() -> m.Reply[m.ReportsData]:
        """The newest 200, newest first."""
        data = m.ReportsData(reports=engine.reports.all())
        return m.Reply(data=data, meta=meta("Observatory event log"))

    @r.get(
        "/reports/{id}.pdf",
        response_class=FileResponse,
        responses={200: {"description": "The report", "content": {"application/pdf": {}}}},
    )
    def report_file(id: Annotated[str, Path(max_length=64)]) -> Response:
        """The PDF itself."""
        return FileResponse(engine.reports.file(id), media_type="application/pdf")

    @r.get("/reports/{id}")
    def report(id: Annotated[str, Path(max_length=64)]) -> m.Reply[m.ReportData]:
        """One report, and whether it is ready."""
        return m.Reply(data=engine.reports.get(id), meta=meta("Observatory event log"))

    return r


def create_app(engine: Engine) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        engine.start()
        yield
        engine.close()

    app = FastAPI(
        title="Observatory engine",
        version=__version__,
        lifespan=lifespan,
        openapi_url=f"{PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        servers=[{"url": f"http://127.0.0.1:{engine.config.api.port}"}],
    )
    # Only answer to local names, so a web page cannot reach the engine by a trick address.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.add_middleware(
        CORSMiddleware,
        allow_origins=engine.config.api.allowed_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> Any:
        return error(exc.status, exc.code, exc.message, exc.suggestions)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> Any:
        first = exc.errors()[0]
        where = first["loc"][-1] if first["loc"] else "request"
        return error(400, "bad_request", f"{where}: {first['msg']}")

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> Any:
        code = "not_found" if exc.status_code == 404 else "bad_request"
        return error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def crash(_: Request, exc: Exception) -> Any:
        log.error("unexpected error", exc_info=exc)
        return error(500, "internal_error", "Something went wrong. The engine log has details.")

    app.include_router(stage_one(engine), prefix=PREFIX)
    app.include_router(stage_two(engine), prefix=PREFIX)
    app.include_router(stage_three(engine), prefix=PREFIX)
    app.include_router(stage_four(engine), prefix=PREFIX)
    app.include_router(stage_five(engine), prefix=PREFIX)
    app.include_router(stage_six(engine), prefix=PREFIX)
    app.include_router(stage_seven(engine), prefix=PREFIX)
    _tidy_schema(app)
    return app


def _tidy_schema(app: FastAPI) -> None:
    """FastAPI documents its own 422 error, but this API always sends 400 instead."""
    build = app.openapi

    def openapi() -> dict[str, Any]:
        schema = build()
        for path in schema["paths"].values():
            for operation in path.values():
                operation["responses"].pop("422", None)
        for unused in ("HTTPValidationError", "ValidationError"):
            schema["components"]["schemas"].pop(unused, None)
        return schema

    app.openapi = openapi  # type: ignore[method-assign]
