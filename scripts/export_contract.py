"""Rewrite contract/openapi.json and the working examples.

    uv run python scripts/export_contract.py

They are made by the engine from saved replies, for Greenwich at a fixed moment, so they never
change by themselves. Examples for later stages are written by hand and are not touched.
"""

import asyncio
import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from engine.api import models as m
from engine.api.app import PREFIX, create_app
from engine.api.stream import message, stream
from engine.config import Config
from engine.service import Engine
from tests.fakes import FakeInternet

ROOT = Path(__file__).parents[1]
CONTRACT = ROOT / "contract"
MOMENT = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
GREENWICH = {"latitude": 51.4769, "longitude": 0.0005, "elevation_m": 46}

# Example file: the request it answers. All made by the engine itself.
GENERATED = {
    "health.json": "/health",
    "objects_search.json": "/objects/search?q=orion",
    "objects_search_empty.json": "/objects/search?q=zzzz",
    "object.json": "/objects/M42",
    "object_always_up.json": "/objects/Polaris",
    "object_never_rises.json": "/objects/Acrux",
    "object_near_sun.json": "/objects/Mercury",
    "sky_tonight.json": "/sky/tonight",
    "error_object_not_found.json": "/objects/Jupitr",
    "error_bad_request.json": "/objects/search?q=",
    "error_not_available_yet.json": "/asteroids/approaches",
    "satellites.json": "/satellites",
    "satellite_track.json": "/satellites/25544/track?minutes=5",
    "satellite_passes.json": "/satellites/25544/passes",
    "satellite_passes_too_high.json": "/satellites/28912/passes",
    "error_satellite_not_found.json": "/satellites/1/track",
    "sun.json": "/sun",
    "events.json": "/events",
    "events_empty.json": "/events?type=fireball",
    "error_event_not_found.json": "/events/evt_NOTREAL",
}

# Every example file and the model it must match.
EXAMPLES: dict[str, Any] = {
    "health.json": m.Reply[m.HealthData],
    "objects_search.json": m.Reply[m.SearchData],
    "objects_search_empty.json": m.Reply[m.SearchData],
    "object.json": m.Reply[m.ObjectData],
    "object_always_up.json": m.Reply[m.ObjectData],
    "object_never_rises.json": m.Reply[m.ObjectData],
    "object_near_sun.json": m.Reply[m.ObjectData],
    "sky_tonight.json": m.Reply[m.TonightData],
    "error_object_not_found.json": m.ErrorReply,
    "error_bad_request.json": m.ErrorReply,
    "error_not_available_yet.json": m.ErrorReply,
    "error_location_not_set.json": m.ErrorReply,
    "error_source_down.json": m.ErrorReply,
    "error_event_not_found.json": m.ErrorReply,
    "error_no_sun_data.json": m.ErrorReply,
    "sun.json": m.Reply[m.SunData],
    "sun_stale.json": m.Reply[m.SunData],
    "events.json": m.Reply[m.EventsData],
    "events_empty.json": m.Reply[m.EventsData],
    "event.json": m.Reply[m.Event],
    "draft/future_event_types.json": m.Reply[m.EventsData],
    "satellites.json": m.Reply[m.SatellitesData],
    "satellite_track.json": m.Reply[m.TrackData],
    "satellite_passes.json": m.Reply[m.PassesData],
    "satellite_passes_too_high.json": m.Reply[m.PassesData],
    "error_satellite_not_found.json": m.ErrorReply,
    "draft/asteroid_approaches.json": m.Reply[m.ApproachesData],
    "draft/sites_best.json": m.Reply[m.SitesData],
    "draft/radio_spectrograms.json": m.Reply[m.SpectrogramsData],
    "draft/archive_images.json": m.Reply[m.ArchiveData],
    "draft/jarvis_ask_request.json": m.AskRequest,
    "draft/jarvis_ask.json": m.Reply[m.AskData],
    "draft/jarvis_ask_no_answer.json": m.Reply[m.AskData],
    "draft/report_request.json": m.ReportRequest,
    "draft/report.json": m.Reply[m.ReportData],
}


def text(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def build(ephemeris: Path) -> dict[str, str]:
    """Everything the engine itself writes: file name and contents."""
    out: dict[str, str] = {}
    with (
        tempfile.TemporaryDirectory() as folder,
        patch("engine.clock.now", return_value=MOMENT),
    ):
        base = {"storage": {"data_dir": folder}}
        nowhere = Engine(
            Config.model_validate(base),
            httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))),
        )
        nowhere.ephemeris.path = ephemeris
        client = TestClient(create_app(nowhere), base_url="http://127.0.0.1")
        out["openapi.json"] = text(client.app.openapi())  # type: ignore[attr-defined]
        reply = client.get(f"{PREFIX}/objects/M42").json()
        out["examples/error_location_not_set.json"] = text(reply)
        reply = client.get(f"{PREFIX}/sun").json()
        out["examples/error_no_sun_data.json"] = text(reply)
        nowhere.close()

        engine = Engine(
            Config.model_validate({**base, "location": GREENWICH}),
            FakeInternet().client,
        )
        engine.ephemeris.path = ephemeris
        engine.load_sky()
        for source in engine.collectors:
            if source.interval:
                source.collect()
        client = TestClient(create_app(engine), base_url="http://127.0.0.1")
        for file, path in GENERATED.items():
            out[f"examples/{file}"] = text(client.get(PREFIX + path).json())
        down = client.get(f"{PREFIX}/objects/HD 209458").json()
        out["examples/error_source_down.json"] = text(down)
        flare = engine.events.page(types=["solar_flare"])[0][0]
        out["examples/event.json"] = text(client.get(f"{PREFIX}/events/{flare.id}").json())
        out["examples/stream.txt"] = asyncio.run(stream_example(engine))
        with patch("engine.clock.now", return_value=MOMENT + timedelta(hours=8)):
            out["examples/sun_stale.json"] = text(client.get(f"{PREFIX}/sun").json())
        engine.close()
    return out


async def stream_example(engine: Engine) -> str:
    """What a browser gets when it reconnects having seen only change number 6."""
    frames = []
    live = stream(engine, 6, poll=0)
    async for frame in live:
        frames.append(frame)
        if len(frames) == 4:
            break
    kp = next(s for s in engine.source_health() if s.name == "noaa_kp")
    return "".join([*frames, message("source.status", kp.model_dump_json())])


if __name__ == "__main__":
    for name, content in build(ROOT / "data" / "de440s.bsp").items():
        (CONTRACT / name).write_text(content, encoding="utf-8")
        print("wrote", name)
