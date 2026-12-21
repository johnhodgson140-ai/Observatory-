"""A pretend internet that serves the saved NOAA and NASA replies."""

from collections import Counter
from collections.abc import Callable

import httpx

from engine.collectors.noaa import SITE
from tests.conftest import FIXTURES

NOAA_FILES = {
    "/json/goes/primary/xray-flares-latest.json": "latest.json",
    "/json/goes/primary/xray-flares-7-day.json": "flares_with_made_up_m_class.json",
    "/json/goes/primary/xrays-6-hour.json": "xrays.json",
    "/products/noaa-planetary-k-index.json": "kp.json",
    "/products/alerts.json": "alerts.json",
}
PICTURE = FIXTURES / "sdo" / "latest_1024_0193.jpg"


class FakeInternet:
    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.replace: dict[str, Callable[[], httpx.Response]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls[path] += 1
        for part, reply in self.replace.items():
            if part in str(request.url):
                return reply()
        if request.url.host == "sdo.gsfc.nasa.gov":
            changed = "Mon, 21 Dec 2026 21:52:07 GMT"
            if request.headers.get("If-Modified-Since") == changed:
                return httpx.Response(304)
            return httpx.Response(
                200, content=PICTURE.read_bytes(), headers={"Last-Modified": changed}
            )
        if request.url.host == "celestrak.org":
            group = request.url.params["GROUP"]
            self.calls[group] += 1
            file = FIXTURES / "celestrak" / f"{group}.csv"
            return httpx.Response(200, content=file.read_bytes())
        if request.url.host == "ssd-api.jpl.nasa.gov":
            file = FIXTURES / "jpl" / path[1:].replace(".api", ".json")
            return httpx.Response(200, content=file.read_bytes())
        if request.url.host == "api.open-meteo.com":
            file = FIXTURES / "open_meteo" / "made_up_reply.json"
            return httpx.Response(200, content=file.read_bytes())
        if str(request.url).startswith(SITE) and path in NOAA_FILES:
            return httpx.Response(200, content=(FIXTURES / "noaa" / NOAA_FILES[path]).read_bytes())
        return httpx.Response(503)

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))
