"""A pretend internet that serves the saved NOAA and NASA replies."""

import io
import json
import sys
from collections import Counter
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
from astropy.io import fits
from astroquery.eso import EsoClass
from astroquery.mast import MastMissionsClass, ObservationsClass
from PIL import Image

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


def white_edged_jpeg() -> bytes:
    """Like MAST's previews: a dark picture in the middle of a white area."""
    picture = Image.new("RGB", (900, 700), "white")
    picture.paste((40, 60, 120), (200, 100, 700, 500))
    out = io.BytesIO()
    picture.save(out, "JPEG")
    return out.getvalue()


def made_up_fits(**header: Any) -> bytes:
    """A small picture with one bright spot near the top left, as FITS counts from the bottom."""
    data = np.full((60, 80), 100, dtype="f4") + np.arange(80, dtype="f4")
    data[50:54, 8:12] = 5000
    part = fits.PrimaryHDU(data)
    for key, value in header.items():
        part.header[key.replace("_", "-")] = value
    out = io.BytesIO()
    part.writeto(out)
    return out.getvalue()


def saved(name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads((FIXTURES / "archives" / name).read_text("utf-8"))
    return rows


class FakeAstroquery:
    """Answers the calls we make to Astroquery with replies saved from the real archives."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.fail: Exception | None = None

    def install(self, patch: Callable[[Any, str, Any], Any]) -> None:
        patch(ObservationsClass, "query_criteria", self.pictures)
        fake = self
        patch(
            MastMissionsClass, "query_region",
            lambda service, place, **_: fake.observations(service.mission, place),
        )  # fmt: skip
        patch(EsoClass, "tap", lambda _: FakeTap(fake))

    def _ask(self, **what: Any) -> None:
        self.asked.append(what)
        if self.fail:
            raise self.fail

    def pictures(self, **where: Any) -> list[dict[str, Any]]:
        self._ask(service="pictures", **where)
        if "target_name" in where:
            return saved("jupiter_pictures.json")
        kind = "hst" if where["obs_collection"] == "HST" else "jwst"
        return [
            r for r in saved(f"m57_{kind}_pictures.json")
            if r["proposal_id"] in where["proposal_id"]
        ]  # fmt: skip

    def observations(self, mission: str, place: Any) -> list[dict[str, Any]]:
        self._ask(service="observations", mission=mission)
        near = abs(place.ra.deg - 283.4) < 1
        return saved(f"m57_{mission}_observations.json") if near else []


class FakeTap:
    """ESO's search service."""

    def __init__(self, fake: FakeAstroquery) -> None:
        self.fake = fake
        self._session = SimpleNamespace(request=None)

    def search(self, question: str) -> Any:
        self.fake._ask(service="eso", question=question)
        rows = saved("m42_eso.json") if "circle('', 83.8" in question else []
        return SimpleNamespace(to_table=lambda: rows)


class FakeModel:
    """Plays the model: gives these replies in turn, or calls them if they are functions."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.asked: list[str] = []

    def ask(self, rules: str, question: str, shape: dict[str, Any], seconds: float) -> Any:
        self.asked.append(question)
        reply = self.replies.pop(0)
        return reply(rules, question, shape, seconds) if callable(reply) else reply


def lookup(tool: str, **options: Any) -> dict[str, Any]:
    blank = {"object": None, "types": None, "since": None, "until": None, "days": None}
    return {"lookups": [{"tool": tool, **blank, **options}], "sentences": [], "cannot": None}


def say(*sentences: tuple[str, list[str]], cannot: str | None = None) -> dict[str, Any]:
    return {
        "lookups": [],
        "sentences": [{"text": t, "evidence": e} for t, e in sentences],
        "cannot": cannot,
    }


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
        if request.url.host == "mast.stsci.edu":
            return httpx.Response(200, content=white_edged_jpeg())
        if request.url.host == "dataportal.eso.org":
            return httpx.Response(200, content=made_up_fits())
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
