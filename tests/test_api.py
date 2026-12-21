import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from engine.api.app import PREFIX, create_app
from engine.service import Engine
from scripts.export_contract import CONTRACT, EXAMPLES, build
from tests.conftest import FIXTURES, make_config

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
def client(tmp_path: Path, ephemeris: Path) -> Iterator[TestClient]:
    with make_client(tmp_path, ephemeris, "greenwich") as c:
        yield c


def get(client: TestClient, path: str, status: int = 200) -> Any:
    reply = client.get(PREFIX + path)
    assert reply.status_code == status, reply.text
    return reply.json()


def test_health_and_object(client: TestClient) -> None:
    assert get(client, "/health")["data"]["status"] == "ok"
    data = get(client, "/objects/M 42")["data"]
    assert data["name"] == "Orion Nebula" and data["time"].endswith("Z")
    warnings = get(client, "/objects/sun")["data"]["warnings"]
    assert "Never point" in warnings[0]["message"]


def test_errors(client: TestClient) -> None:
    typo = get(client, "/objects/Jupitr", 404)["error"]
    assert typo["code"] == "object_not_found" and typo["suggestions"] == ["Jupiter"]
    assert get(client, "/objects/HD 1", 503)["error"]["code"] == "lookup_unavailable"
    assert get(client, "/objects/search", 400)["error"]["code"] == "bad_request"
    assert get(client, "/nowhere", 404)["error"]["code"] == "not_found"
    assert get(client, "/events", 404)["error"]["code"] == "not_available_yet"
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
