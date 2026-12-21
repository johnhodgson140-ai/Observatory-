"""Rewrite contract/openapi.json and the stage 1 examples.

    uv run python scripts/export_contract.py

Stage 1 examples are real calculations for Greenwich at a fixed moment, so they never change
by themselves. Examples for later stages are written by hand and are not touched.
"""

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from engine.api import models as m
from engine.api.app import PREFIX, create_app
from engine.config import Config
from engine.service import Engine

ROOT = Path(__file__).parents[1]
CONTRACT = ROOT / "contract"
MOMENT = datetime(2026, 12, 21, 21, 30, tzinfo=UTC)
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
    "error_not_available_yet.json": "/sun",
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
    "draft/sun.json": m.Reply[m.SunData],
    "draft/sun_stale.json": m.Reply[m.SunData],
    "draft/events.json": m.Reply[m.EventsData],
    "draft/events_empty.json": m.Reply[m.EventsData],
    "draft/event.json": m.Reply[m.Event],
    "draft/satellites.json": m.Reply[m.SatellitesData],
    "draft/satellite_track.json": m.Reply[m.TrackData],
    "draft/satellite_passes.json": m.Reply[m.PassesData],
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


def offline(_: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


def build(ephemeris: Path) -> dict[str, str]:
    """Everything the engine itself writes: file name and contents."""
    out: dict[str, str] = {}
    with (
        tempfile.TemporaryDirectory() as folder,
        patch("engine.clock.now", return_value=MOMENT),
    ):
        base = {"storage": {"data_dir": folder}}
        nowhere = Engine(
            Config.model_validate(base), httpx.Client(transport=httpx.MockTransport(offline))
        )
        nowhere.ephemeris.path = ephemeris
        client = TestClient(create_app(nowhere), base_url="http://127.0.0.1")
        out["openapi.json"] = text(client.app.openapi())  # type: ignore[attr-defined]
        reply = client.get(f"{PREFIX}/objects/M42").json()
        out["examples/error_location_not_set.json"] = text(reply)
        nowhere.close()

        engine = Engine(
            Config.model_validate({**base, "location": GREENWICH}),
            httpx.Client(transport=httpx.MockTransport(offline)),
        )
        engine.ephemeris.path = ephemeris
        engine.load_sky()
        client = TestClient(create_app(engine), base_url="http://127.0.0.1")
        for file, path in GENERATED.items():
            out[f"examples/{file}"] = text(client.get(PREFIX + path).json())
        down = client.get(f"{PREFIX}/objects/HD 209458").json()
        out["examples/error_source_down.json"] = text(down)
        engine.close()
    return out


if __name__ == "__main__":
    for name, content in build(ROOT / "data" / "de440s.bsp").items():
        (CONTRACT / name).write_text(content, encoding="utf-8")
        print("wrote", name)
