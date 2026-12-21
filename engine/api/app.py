"""The web side: routes, error shapes and access rules. No user interface."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from engine import __version__, clock
from engine.api import models as m
from engine.errors import ApiError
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


def planned() -> APIRouter:
    """Later stages. The shapes are drafts, and every call says so."""
    r = APIRouter(responses=ERRORS)

    def add(stage: int, method: str, path: str, model: Any, handler: Any, text: str) -> None:
        extra: dict[str, Any] = {"x-stage": stage, "x-draft": True}
        kwargs: dict[str, Any] = {}
        if isinstance(model, str):
            kwargs = {"response_class": Response, "response_model": None}
            extra["responses"] = {"200": {"description": text, "content": {model: {}}}}
        else:
            kwargs = {"response_model": m.Reply[model]}
        r.add_api_route(
            path, handler, methods=[method], tags=[f"Stage {stage} (draft)"],
            summary=text, openapi_extra=extra, **kwargs,
        )  # fmt: skip

    def later(stage: int) -> ApiError:
        return ApiError(404, "not_available_yet", f"This arrives in stage {stage}.")

    Limit = Annotated[int, Query(ge=1, le=500)]
    Status = Literal["candidate", "confirmed", "retracted"]
    OptTime = datetime | None

    def sun() -> None:
        raise later(2)

    def sun_image(wavelength: str) -> None:
        raise later(2)

    def events(
        since: OptTime = None, until: OptTime = None, type: str | None = None,
        status: Status | None = None, favourite: bool | None = None,
        limit: Limit = 50, cursor: str | None = None,
    ) -> None:  # fmt: skip
        raise later(2)

    def event(id: str) -> None:
        raise later(2)

    def stream() -> None:
        raise later(2)

    def satellites(group: str = "stations") -> None:
        raise later(3)

    def track(norad_id: int, minutes: Annotated[int, Query(ge=1, le=1440)] = 90) -> None:
        raise later(3)

    def passes(norad_id: int) -> None:
        raise later(3)

    def approaches(days: Annotated[int, Query(ge=1, le=60)] = 7) -> None:
        raise later(4)

    def sites(object: str) -> None:
        raise later(4)

    def spectrograms(station: str | None = None, since: OptTime = None) -> None:
        raise later(5)

    def spectrogram_image(id: str) -> None:
        raise later(5)

    def archive(object: str) -> None:
        raise later(6)

    def ask(body: m.AskRequest) -> None:
        raise later(7)

    def make_report(body: m.ReportRequest) -> None:
        raise later(7)

    def report(id: str) -> None:
        raise later(7)

    add(2, "GET", "/sun", m.SunData, sun, "Latest images, flares, X-ray level and Kp")
    add(2, "GET", "/sun/image/{wavelength}", "image/jpeg", sun_image, "The cached image file")
    add(2, "GET", "/events", m.EventsData, events, "Events, newest first")
    add(2, "GET", "/events/{id}", m.Event, event, "One event")
    add(2, "GET", "/stream", "text/event-stream", stream, "Live events (Server-Sent Events)")
    add(3, "GET", "/satellites", m.SatellitesData, satellites, "Positions now, for one group")
    add(3, "GET", "/satellites/{norad_id}/track", m.TrackData, track, "Path over the ground")
    add(3, "GET", "/satellites/{norad_id}/passes", m.PassesData, passes, "Visible passes")
    add(4, "GET", "/asteroids/approaches", m.ApproachesData, approaches, "Asteroids passing Earth")
    add(4, "GET", "/sites/best", m.SitesData, sites, "Observatory sites ranked for an object")
    add(5, "GET", "/radio/spectrograms", m.SpectrogramsData, spectrograms, "Solar spectrograms")
    add(5, "GET", "/radio/spectrograms/{id}/image", "image/png", spectrogram_image, "The image")
    add(6, "GET", "/archive/images", m.ArchiveData, archive, "My photos and public images")
    add(7, "POST", "/jarvis/ask", m.AskData, ask, "An answer built only from engine data")
    add(7, "POST", "/reports", m.ReportData, make_report, "Create a PDF report")
    add(7, "GET", "/reports/{id}", m.ReportData, report, "Fetch a report")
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
    app.include_router(planned(), prefix=PREFIX)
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
