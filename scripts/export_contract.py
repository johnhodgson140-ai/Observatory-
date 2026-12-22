"""Rewrite contract/openapi.json and the working examples.

    uv run python scripts/export_contract.py

They are made by the engine from saved replies, for Greenwich at a fixed moment, so they never
change by themselves.
"""

import asyncio
import gzip
import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from engine.api import models as m
from engine.api.app import PREFIX, create_app
from engine.api.stream import message, stream
from engine.config import Config
from engine.events.cosmic import GCN, LVK, read_notice, record_notice
from engine.events.log import event_id
from engine.radio.spectrum import read_name
from engine.service import Engine
from tests.fakes import (
    FakeAstroquery,
    FakeInternet,
    FakeModel,
    lookup,
    made_up_fits,
    say,
    use_fake_detector,
)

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
    "error_report_not_found.json": "/reports/rep_none",
    "asteroid_approaches.json": "/asteroids/approaches?days=3",
    "sites_best.json": "/sites/best?object=Jupiter",
    "radio_spectrograms.json": "/radio/spectrograms",
    "error_station_not_found.json": "/radio/spectrograms?station=GLASGOW_02",
    "events_radio_bursts.json": "/events?type=solar_radio_burst",
    "archive_images.json": "/archive/images?object=M57",
    "archive_images_searching.json": "/archive/images?object=M13",
    "archive_photos.json": "/archive/photos",
    "error_photo_not_found.json": "/archive/images/photo_none/preview",
    "satellites.json": "/satellites",
    "satellite_track.json": "/satellites/25544/track?minutes=5",
    "satellite_passes.json": "/satellites/25544/passes",
    "satellite_passes_too_high.json": "/satellites/28912/passes",
    "error_satellite_not_found.json": "/satellites/1/track",
    "sun.json": "/sun",
    "events.json": "/events",
    "events_fireballs.json": "/events?type=fireball&limit=3",
    "events_empty.json": "/events?type=satellite_pass",
    "error_event_not_found.json": "/events/evt_NOTREAL",
}

# Real alerts, played back in order. The example is what the event looks like afterwards.
ALERTS = {
    "event_cosmic_alert.json": ["S251112cm_4_update.json.gz"],
    "event_cosmic_alert_retracted.json": [
        "S250720j_1_preliminary.json",
        "S250720j_3_retraction.json",
    ],
}

# One that the published list confirms, and one that it does not have.
RADIO = ["GLASGOW_20261112_141500_01.fit.gz", "Australia-ASSA_20261209_042959_63.fit.gz"]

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
    "error_report_not_found.json": m.ErrorReply,
    "error_jarvis_off.json": m.ErrorReply,
    "error_location_not_set.json": m.ErrorReply,
    "error_source_down.json": m.ErrorReply,
    "error_event_not_found.json": m.ErrorReply,
    "error_no_sun_data.json": m.ErrorReply,
    "sun.json": m.Reply[m.SunData],
    "sun_stale.json": m.Reply[m.SunData],
    "events.json": m.Reply[m.EventsData],
    "events_fireballs.json": m.Reply[m.EventsData],
    "event_cosmic_alert.json": m.Reply[m.Event],
    "event_cosmic_alert_retracted.json": m.Reply[m.Event],
    "events_empty.json": m.Reply[m.EventsData],
    "event.json": m.Reply[m.Event],
    "satellites.json": m.Reply[m.SatellitesData],
    "satellite_track.json": m.Reply[m.TrackData],
    "satellite_passes.json": m.Reply[m.PassesData],
    "satellite_passes_too_high.json": m.Reply[m.PassesData],
    "error_satellite_not_found.json": m.ErrorReply,
    "asteroid_approaches.json": m.Reply[m.ApproachesData],
    "sites_best.json": m.Reply[m.SitesData],
    "events_radio_bursts.json": m.Reply[m.EventsData],
    "error_station_not_found.json": m.ErrorReply,
    "radio_spectrograms.json": m.Reply[m.SpectrogramsData],
    "archive_images.json": m.Reply[m.ArchiveData],
    "archive_images_searching.json": m.Reply[m.ArchiveData],
    "archive_photos.json": m.Reply[m.PhotosData],
    "archive_photo_tag_request.json": m.PhotoTag,
    "archive_photo_tag.json": m.Reply[m.Photo],
    "error_photo_not_found.json": m.ErrorReply,
    "jarvis_ask_request.json": m.AskRequest,
    "jarvis_ask.json": m.Reply[m.AskData],
    "jarvis_ask_no_answer.json": m.Reply[m.AskData],
    "report_request.json": m.ReportRequest,
    "report_pending.json": m.Reply[m.ReportData],
    "report.json": m.Reply[m.ReportData],
    "reports.json": m.Reply[m.ReportsData],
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
        base = {
            "storage": {"data_dir": f"{folder}/data"},
            "photos": {"folder": f"{folder}/photos"},
        }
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
        question = {"question": "Were there any strong solar flares today?"}
        reply = client.post(f"{PREFIX}/jarvis/ask", json=question).json()
        out["examples/error_jarvis_off.json"] = text(reply)
        out["examples/jarvis_ask_request.json"] = text(question)
        nowhere.close()

        engine = Engine(
            Config.model_validate({**base, "location": GREENWICH, "jarvis": {"enabled": True}}),
            FakeInternet().client,
        )
        engine.ephemeris.path = ephemeris
        engine.load_sky()
        use_fake_detector(engine)  # it gives the real detector's scores for the saved files
        for name in RADIO:
            # Two real spectra from earlier days, as if they had arrived at the time.
            with patch("engine.clock.now", return_value=read_name(name).start + timedelta(hours=1)):
                raw = (ROOT / "tests" / "fixtures" / "callisto" / name).read_bytes()
                engine.radio.store(engine.radio.parse(([(name, raw)], [])))
        # A made-up photo, named the way MicroObservatory names its files.
        engine.photos.folder.mkdir()
        photo = engine.photos.folder / "RingNebulaM5261218230121.FITS"
        photo.write_bytes(made_up_fits(OBJECT="Ring Nebula", EXPTIME=60.0, FILTER="Clear"))
        engine.photos.collect()  # the first look only notes its size
        astroquery = FakeAstroquery()
        with patch("engine.collectors.archives.PAUSE", 0), pytest.MonkeyPatch.context() as swap:
            astroquery.install(swap.setattr)
            for archive in engine.searches.archives:
                engine.searches.run(archive, engine.find("M57"))
        for source in engine.collectors:
            if source.interval:
                source.collect()
        client = TestClient(create_app(engine), base_url="http://127.0.0.1")
        for file, path in GENERATED.items():
            out[f"examples/{file}"] = text(client.get(PREFIX + path).json())
        tag = {"object": "M57", "telescope": "MicroObservatory"}
        out["examples/archive_photo_tag_request.json"] = text(tag)
        (mine,) = client.get(f"{PREFIX}/archive/photos").json()["data"]["photos"]
        reply = client.post(f"{PREFIX}/archive/photos/{mine['id']}/tag", json=tag).json()
        out["examples/archive_photo_tag.json"] = text(reply)
        down = client.get(f"{PREFIX}/objects/HD 209458").json()
        out["examples/error_source_down.json"] = text(down)
        flare = engine.events.page(types=["solar_flare"])[0][0]
        out["examples/event.json"] = text(client.get(f"{PREFIX}/events/{flare.id}").json())
        for file, names in ALERTS.items():
            alert = ""
            for name in names:
                raw = (ROOT / "tests" / "fixtures" / "gcn" / name).read_bytes()
                notice = read_notice(LVK, gzip.decompress(raw) if name.endswith("gz") else raw)
                assert notice
                record_notice(engine.db, engine.events, notice)
                alert = notice.alert
            reply = client.get(f"{PREFIX}/events/{event_id(GCN, alert)}").json()
            out[f"examples/{file}"] = text(reply)
        # What the model says is written here. Everything else in these replies is the engine's.
        fact, seen = "An M2.1 solar flare peaked at 20:41 UTC.", {"number": 1, "supported": True}
        engine.jarvis.model = FakeModel(
            lookup("events", types=["solar_flare"], days=1),
            say((fact, ["E2"])),
            {"results": [seen]},
            say(cannot="outside"),
        )
        reply = client.post(f"{PREFIX}/jarvis/ask", json=question).json()
        out["examples/jarvis_ask.json"] = text(reply)
        other = {"question": "What will the weather be next month?"}
        reply = client.post(f"{PREFIX}/jarvis/ask", json=other).json()
        out["examples/jarvis_ask_no_answer.json"] = text(reply)
        wanted = {"title": "This week", "since": "2026-12-14T00:00:00Z",
                  "until": "2026-12-21T22:00:00Z", "explain": False}  # fmt: skip
        out["examples/report_request.json"] = text(wanted)
        with patch("engine.reports.secrets.token_hex", return_value="0123456789abcdef"):
            reply = client.post(f"{PREFIX}/reports", json=wanted).json()
        out["examples/report_pending.json"] = text(reply)
        engine.reports.make(reply["data"]["id"])
        ready = f"{PREFIX}/reports/{reply['data']['id']}"
        out["examples/report.json"] = text(client.get(ready).json())
        out["examples/reports.json"] = text(client.get(f"{PREFIX}/reports").json())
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
