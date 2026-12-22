import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from engine import clock
from engine.api.app import PREFIX, create_app
from engine.api.models import Event
from engine.api.stream import stream
from engine.collectors.noaa import Flare
from engine.service import Engine
from scripts.export_contract import CONTRACT, EXAMPLES, build
from tests.conftest import FIXTURES, make_config
from tests.fakes import PICTURE, FakeInternet


def frames(text: str) -> list[tuple[str | None, str, Any]]:
    out = []
    for block in text.strip().split("\n\n"):
        parts = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((parts.get("id"), parts["event"], json.loads(parts["data"])))
    return out


async def read(live: AsyncIterator[str], count: int) -> list[tuple[str | None, str, Any]]:
    got = [await anext(live) for _ in range(count)]
    return frames("".join(got))


def test_stream_replays_what_was_missed(engine: Engine) -> None:
    engine.flares.collect()
    engine.alerts.collect()
    newest = engine.events.newest_seq()

    async def check() -> None:
        first, *missed = await read(stream(engine, newest - 2, poll=0), 3)
        assert first[1] == "heartbeat"
        assert [m[0] for m in missed] == [str(newest - 1), str(newest)]
        assert all(m[1].startswith("event.") and Event.model_validate(m[2]) for m in missed)

        live = stream(engine, None, poll=0, heartbeat=60)
        assert (await read(live, 1))[0][1] == "heartbeat"  # a new visitor gets no old events
        engine._use_flares([Flare(begin_time=clock.now(), max_class="X1.0", satellite=18)])
        ((ident, name, data),) = await read(live, 1)
        assert (ident, name) == (str(newest + 1), "event.created")
        assert data["details"]["class"] == "X1.0"
        engine.kp.collect()
        ((ident, name, data),) = await read(live, 1)
        assert ident is None and name == "source.status" and data["name"] == "noaa_kp"

        beats = await read(stream(engine, 10**9, poll=0, heartbeat=0), 3)
        assert [b[1] for b in beats] == ["heartbeat"] * 3

    asyncio.run(check())


def test_sun_and_events(engine: Engine) -> None:
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")
    assert get(client, "/sun", 503)["error"]["code"] == "source_unavailable"
    assert get(client, "/events")["meta"]["stale"] is True  # nothing has been read yet
    get(client, "/sun/image/0171", 503)
    for source in (
        engine.sun_images,
        engine.flares,
        engine.xray,
        engine.kp,
        engine.alerts,
        engine.fireballs,
        engine.asteroids,
        engine.burst_list,
    ):
        source.collect()
    assert get(client, "/events")["meta"]["stale"] is False

    image = client.get(f"{PREFIX}/sun/image/HMIIC")
    assert image.headers["content-type"] == "image/jpeg" and image.content == PICTURE.read_bytes()
    again = {"If-None-Match": image.headers["etag"]}
    assert client.get(f"{PREFIX}/sun/image/hmiic", headers=again).status_code == 304
    assert get(client, "/sun/image/..%5Cx", 404)["error"]["code"] == "image_not_found"
    get(client, "/sun/image/1700", 404)

    found = get(client, "/events?type=solar_flare,geomagnetic_storm")["data"]["events"]
    assert {e["type"] for e in found} == {"solar_flare", "geomagnetic_storm"}
    assert get(client, f"/events/{found[0]['id']}")["data"] == found[0]
    assert get(client, "/events/evt_none", 404)["error"]["code"] == "event_not_found"
    for bad in ("since=yesterday", "since=2026-01-01T00:00:00", "status=maybe", "limit=0",
                "cursor=zz"):  # fmt: skip
        get(client, f"/events?{bad}", 400)
    # /sun links each big flare to its event
    linked = [f["event_id"] for f in get(client, "/sun")["data"]["flares"] if f["event_id"]]
    assert all(get(client, f"/events/{ident}") for ident in linked)


UI = "http://localhost:5173"
REPLY = (FIXTURES / "simbad" / "made_up_reply.json").read_text("utf-8")


def make_client(
    folder: Path, ephemeris: Path, site: str | None, status: int = 503, text: str = ""
) -> TestClient:
    web = httpx.MockTransport(lambda _: httpx.Response(status, text=text))
    config = make_config(site, folder, api={"allowed_origins": [UI]})
    engine = Engine(config, httpx.Client(transport=web))
    engine.ephemeris.path = ephemeris
    engine.load_sky()
    app = create_app(engine)
    return TestClient(app, base_url="http://127.0.0.1:8787", raise_server_exceptions=False)


@pytest.fixture
def engine(tmp_path: Path, ephemeris: Path) -> Iterator[Engine]:
    made = Engine(make_config("greenwich", tmp_path), FakeInternet().client)
    made.ephemeris.path = ephemeris
    made.load_sky()
    yield made
    made.close()


@pytest.fixture
def client(tmp_path: Path, ephemeris: Path) -> Iterator[TestClient]:
    with make_client(tmp_path, ephemeris, "greenwich") as c:
        yield c


def get(client: TestClient, path: str, status: int = 200) -> Any:
    reply = client.get(PREFIX + path)
    assert reply.status_code == status, reply.text
    return reply.json()


def test_health_and_object(client: TestClient) -> None:
    assert get(client, "/health")["data"]["location_set"] is True
    data = get(client, "/objects/M 42")["data"]
    assert data["name"] == "Orion Nebula" and data["time"].endswith("Z")
    warnings = get(client, "/objects/sun")["data"]["warnings"]
    assert "Never point" in warnings[0]["message"]


def test_errors(client: TestClient) -> None:
    typo = get(client, "/objects/Jupitr", 404)["error"]
    assert typo["code"] == "object_not_found" and typo["suggestions"] == ["Jupiter"]
    assert get(client, "/objects/HD 1", 503)["error"]["code"] == "lookup_unavailable"
    assert get(client, "/objects/search", 400)["error"]["code"] == "bad_request"
    for far in ("0001-01-01T00:00:00%2B14:00", "9999-12-31T23:59:59-14:00"):
        assert get(client, f"/events?since={far}", 400)["error"]["code"] == "bad_request"
    assert get(client, "/nowhere", 404)["error"]["code"] == "not_found"
    assert get(client, "/reports/any", 404)["error"]["code"] == "report_not_found"
    assert get(client, "/health")["data"]["status"] == "degraded"
    get(client, "/objects/Sirius")  # SIMBAD being down must not matter here


def test_object_from_simbad(tmp_path: Path, ephemeris: Path) -> None:
    with make_client(tmp_path, ephemeris, "greenwich", 200, REPLY) as client:
        body = get(client, "/objects/Test's Star")
    assert body["data"]["origin"] == "simbad" and body["data"]["name"] == "Test's Star"
    assert "SIMBAD" in body["meta"]["source"]


def test_without_a_location(tmp_path: Path, ephemeris: Path) -> None:
    with make_client(tmp_path, ephemeris, None) as client:
        assert get(client, "/health")["data"]["location_set"] is False
        assert get(client, "/objects/search?q=m42")["data"]["results"]
        for path in ("/objects/M42", "/sky/tonight"):
            assert get(client, path, 503)["error"]["code"] == "location_not_set"


def test_only_listed_addresses_may_read(client: TestClient) -> None:
    header = "access-control-allow-origin"
    good = client.get(f"{PREFIX}/health", headers={"Origin": UI})
    bad = client.get(f"{PREFIX}/health", headers={"Origin": "http://evil.example"})
    assert good.headers[header] == UI and header not in bad.headers
    fake = client.get(f"{PREFIX}/health", headers={"Host": "evil.example"})
    assert fake.status_code == 400


def files() -> list[str]:
    folder = CONTRACT / "examples"
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.json"))


def test_every_example_is_known() -> None:
    assert files() == sorted(EXAMPLES)


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_example_matches_the_live_model(name: str) -> None:
    raw = json.loads((CONTRACT / "examples" / name).read_text("utf-8"))
    parsed = EXAMPLES[name].model_validate(raw)
    # Same fields and values both ways, so nothing is missing, extra or out of date.
    assert json.loads(parsed.model_dump_json()) == raw


def test_every_endpoint_has_an_example() -> None:
    spec = json.loads((CONTRACT / "openapi.json").read_text("utf-8"))
    used = set()
    for path in spec["paths"].values():
        for operation in path.values():
            schema = operation["responses"]["200"]["content"].get("application/json")
            if schema:
                used.add(schema["schema"]["$ref"].rsplit("/", 1)[1])
    shown = {
        getattr(model, "__name__", "").replace("[", "_").rstrip("]") for model in EXAMPLES.values()
    }
    assert {u.rstrip("_") for u in used} <= shown, used


def test_contract_files_are_up_to_date(ephemeris: Path) -> None:
    for name, content in build(ephemeris).items():
        assert (CONTRACT / name).read_text("utf-8") == content, f"run export_contract.py: {name}"
