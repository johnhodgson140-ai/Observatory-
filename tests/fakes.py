"""A pretend internet that serves the saved NOAA and NASA replies."""

import sys
from collections import Counter
from collections.abc import Callable
from typing import Any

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


def use_fake_detector(engine: Any, fault: str = "none") -> None:
    """Swap FlareSense for tests/fake_detector.py, whether or not the real one is installed."""
    detector = engine.detector
    detector.command = [sys.executable, str(FIXTURES.parent / "fake_detector.py"), fault]
    detector.ready = True
    detector.model.parent.mkdir(parents=True, exist_ok=True)
    detector.model.touch()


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
        if request.url.host == "soleil.i4ds.ch":
            return self.callisto(request)
        if request.url.host == "api.open-meteo.com":
            file = FIXTURES / "open_meteo" / "made_up_reply.json"
            return httpx.Response(200, content=file.read_bytes())
        if str(request.url).startswith(SITE) and path in NOAA_FILES:
            return httpx.Response(200, content=(FIXTURES / "noaa" / NOAA_FILES[path]).read_bytes())
        return httpx.Response(503)

    @staticmethod
    def callisto(request: httpx.Request) -> httpx.Response:
        """Its web server: a folder for each day, with a filter, and the monthly lists."""
        folder, name = FIXTURES / "callisto", request.url.path.rsplit("/", 1)[1]
        if name:
            file = folder / name
            if not file.exists():
                return httpx.Response(404)
            headers = {"Last-Modified": "Fri, 18 Dec 2026 19:32:10 GMT"}
            if request.headers.get("If-Modified-Since") == headers["Last-Modified"]:
                return httpx.Response(304)
            return httpx.Response(200, content=file.read_bytes(), headers=headers)
        day = "".join(request.url.path.split("/")[-4:-1])
        files = sorted(folder.glob(request.url.params["P"].replace("_*", f"_{day}_*")))
        rows = "".join(f'<tr><td><a href="{f.name}">{f.name}</a></td></tr>\n' for f in files)
        return httpx.Response(200, text=f"<table>{rows}</table>")

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))
