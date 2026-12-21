"""Stage 6: public archives and my own photos. The archive replies are real ones."""

import gzip
import io
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import ExifTags, Image

from engine.api.app import PREFIX, create_app
from engine.astro.catalogue import Catalogue
from engine.collectors.archives import MastCollector, inside, projects
from engine.collectors.base import SourceError
from engine.images import preview
from engine.images.facts import Facts, fits_time, from_name, guess, known_telescope
from engine.service import Engine
from tests.conftest import make_config
from tests.fakes import FakeAstroquery, FakeInternet, made_up_fits, saved, white_edged_jpeg
from tests.test_space_weather import Clock

NOW = datetime(2026, 12, 21, 22, 5, tzinfo=UTC)
MICRO = "RingNebulaM5261218230121.FITS"
World = tuple[Engine, FakeInternet, FakeAstroquery, Clock]


@pytest.fixture(scope="module")
def catalogue() -> Catalogue:
    return Catalogue()


@pytest.fixture
def world(tmp_path: Path, ephemeris: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setattr("engine.collectors.archives.PAUSE", 0)
    clock, web, archives = Clock(), FakeInternet(), FakeAstroquery()
    clock.time = NOW
    monkeypatch.setattr("engine.clock.now", clock)
    archives.install(monkeypatch.setattr)
    engine = Engine(make_config(None, tmp_path), web.client)
    engine.ephemeris.path = ephemeris
    yield engine, web, archives, clock
    engine.close()


def add(engine: Engine, name: str, body: bytes) -> Path:
    path = engine.photos.folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def scan(engine: Engine) -> None:
    """The first look only notes sizes, in case a file is still being copied."""
    engine.photos.collect()
    engine.photos.collect()


def look(engine: Engine, name: str) -> Any:
    """Ask, let the searches finish, and ask again."""
    engine.archive_images(name)
    for archive in engine.searches.archives:
        waiting = engine.searches._waiting[archive.name]
        while not waiting.empty():
            engine.searches.run(archive, waiting.get())
    return engine.archive_images(name)


def picture(size: tuple[int, int] = (60, 40), kind: str = "JPEG", **options: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, kind, **options)
    return out.getvalue()


# ---------------------------------------------------------------- the goal of this stage


def test_my_photo_beside_a_professional_one(world: World) -> None:
    engine, _, _, _ = world
    add(engine, MICRO, made_up_fits())
    scan(engine)
    data = look(engine, "M57")
    assert data.object == "Ring Nebula"
    mine, *others = data.images
    assert mine.origin == "mine" and mine.telescope == "MicroObservatory"
    assert mine.taken_at == datetime(2026, 12, 18, 23, 1, 21, tzinfo=UTC)
    assert "Smithsonian" in mine.credit
    assert {i.telescope for i in others} == {"Hubble Space Telescope", "James Webb Space Telescope"}
    for image in others:
        assert image.origin == "archive" and image.taken_at and image.credit.startswith("NASA, ESA")
        assert image.licence == "Public domain (CC0)" and image.source_url and image.preview_url
    assert others[0].colour, "colour pictures come first"
    assert [s.status for s in data.searches] == ["done", "done"]
    assert "not live" in data.note
    assert "live" not in " ".join(i.title for i in others).lower()


# ---------------------------------------------------------------- choosing from the archives


def test_projects() -> None:
    found = projects("hst", saved("m57_hst_observations.json"))
    assert found[:3] == ["12309", "10822", "7632"] and len(found) <= 12
    assert projects("jwst", saved("m57_jwst_observations.json")) == ["1558"]


def test_inside() -> None:
    square = "POLYGON 10 10 12 10 12 12 10 12"
    assert inside(square, 11, 11)
    for ra, dec in ((13, 11), (9, 11), (11, 9), (11, 13)):
        assert not inside(square, ra, dec), (ra, dec)
    assert inside("POLYGON ICRS 359 -1 1 -1 1 1 359 1", 0, 0), "across 0 degrees"
    assert inside(f"UNION J2000 (POLYGON J2000 1 1 2 1 2 2 1 2 {square})", 11, 11)
    assert not inside("", 1, 1) and not inside("CIRCLE 1 1 1", 1, 1)


def test_only_pictures_that_show_it(world: World) -> None:
    engine, _, _, _ = world
    ring = [{**r, "ra": 283.3962, "dec": 33.0292} for r in saved("m57_hst_pictures.json")]
    shown = {f.key for f in engine.mast.choose(ring, "Ring Nebula")}
    assert "mast:hst_12309_01_wfc3_uvis_total_ibh601" in shown
    assert "mast:hst_12309_a2_acs_wfc_total_jbh6a2" not in shown, "that one looks beside it"
    assert len(shown) == 4
    moved = [{**r, "ra": 10.0, "dec": 41.0} for r in ring]
    assert engine.mast.choose(moved, "Ring Nebula") == []


def test_planets(world: World) -> None:
    engine, _, archives, _ = world
    data = look(engine, "Jupiter")
    assert archives.asked[0]["target_name"] == ["JUPITER*", "Jupiter*"]
    assert data.images and all(i.taken_at for i in data.images)
    assert [s.status for s in data.searches] == ["done", "not_searched"]
    rows = {r["target_name"]: r for r in saved("jupiter_pictures.json")}
    for name, right in (("JUPITER", True), ("JUPITER-MAPS", True), ("JUPITER-PARALLEL", False),
                        ("JUPITER-RING-EAST-ANSA", False)):  # fmt: skip
        assert MastCollector._shows(rows[name], "Jupiter") is right
    assert [s.status for s in look(engine, "Moon").searches] == ["not_searched"] * 2


def test_eso(world: World) -> None:
    engine, web, archives, _ = world
    data = look(engine, "M42")
    found = [i for i in data.images if i.credit.startswith("ESO")]
    assert len(found) == 4 and len({i.instrument for i in found}) == 4
    assert found[0].preview_url and not any(i.preview_url for i in found[1:])
    assert all(i.licence == "CC BY 4.0" and i.taken_at for i in found)
    assert sum(n for path, n in web.calls.items() if "soda" in path) == 1
    asked = [a["question"] for a in archives.asked if a["service"] == "eso"]
    assert "circle('', 83.8" in asked[0]


def test_strange_rows_are_left_out(world: World) -> None:
    engine, _, _, _ = world
    good = {**saved("m57_hst_pictures.json")[0], "ra": 283.3962, "dec": 33.0292}
    good["s_region"] = "POLYGON 283 33 284 33 284 34 283 34"
    assert len(engine.mast.choose([good], "x")) == 1
    for change in ({"jpegURL": "https://evil.example/a.jpg"}, {"jpegURL": None},
                   {"jpegURL": "mast:HST/product/../x.jpg"}, {"proposal_id": "1&x=2 "},
                   {"obs_id": None}, {"dataRights": "EXCLUSIVE_ACCESS"},
                   {"instrument_name": "COS/FUV"}):  # fmt: skip
        assert engine.mast.choose([{**good, **change}], "x") == [], change
    (odd,) = engine.mast.choose([{**good, "t_min": None, "proposal_pi": None}], "x")
    assert odd.taken_at is None and odd.credit == "NASA, ESA, STScI"


# ---------------------------------------------------------------- searching politely


def test_answers_at_once_and_asks_once(world: World) -> None:
    engine, web, archives, clock = world
    first = engine.archive_images("M57")
    assert [s.status for s in first.searches] == ["searching"] * 2 and not archives.asked
    engine.archive_images("M57")
    assert engine.searches._waiting["mast"].qsize() == 1, "not queued twice"
    look(engine, "M57")
    asked, calls = len(archives.asked), web.calls.total()
    clock.time += timedelta(days=29)
    look(engine, "Ring Nebula")
    assert (len(archives.asked), web.calls.total()) == (asked, calls), "kept for 30 days"
    clock.time += timedelta(days=2)
    look(engine, "M57")
    assert len(archives.asked) > asked


def test_a_failed_search_is_not_nothing_found(world: World) -> None:
    engine, _, archives, clock = world
    look(engine, "M57")
    clock.time += timedelta(days=31)
    archives.fail = TimeoutError("Read timed out.")
    data = look(engine, "M57")
    assert [s.status for s in data.searches] == ["failed"] * 2
    assert "too long" in str(data.searches[0].message)
    assert data.images, "what was found before is still shown"
    asked = len(archives.asked)
    look(engine, "M57")
    assert len(archives.asked) == asked, "it waits before trying again"
    archives.fail = None
    clock.time += timedelta(minutes=2)
    assert [s.status for s in look(engine, "M57").searches] == ["done"] * 2


def test_refused(world: World) -> None:
    engine, _, archives, clock = world
    error = RuntimeError("no")
    error.response = httpx.Response(403)  # type: ignore[attr-defined]
    archives.fail = error
    look(engine, "M57")
    clock.time += timedelta(days=9)
    asked = len(archives.asked)
    assert "refused access" in str(look(engine, "M57").searches[0].message)
    assert len(archives.asked) == asked and engine.mast.health().status == "blocked"


def test_every_request_has_a_time_limit() -> None:
    from types import SimpleNamespace

    from engine.collectors.archives import WAIT, impatient

    seen: dict[str, Any] = {}
    session = SimpleNamespace(request=lambda *_, **options: seen.update(options))
    impatient(session)
    session.request("GET", "x", timeout=None)
    assert seen["timeout"] == (15, WAIT)


def test_preview_trouble(world: World) -> None:
    engine, web, _, clock = world
    web.replace["mast"] = lambda: httpx.Response(200, content=b"<html>")
    data = look(engine, "M57")
    assert data.images and not any(i.preview_url for i in data.images)
    assert data.searches[0].status == "done", "a picture without a preview is still worth a link"
    clock.time += timedelta(days=31)
    before = web.calls.total()
    web.replace["mast"] = lambda: httpx.Response(503)
    data = look(engine, "M57")
    assert data.images and data.searches[0].status == "failed"
    assert web.calls.total() == before + 1, "it stops at the first failure"


def test_preview_storage_limit(world: World) -> None:
    engine, _, _, clock = world
    look(engine, "M57")
    engine.mast.limit = 1
    clock.time += timedelta(hours=1)
    look(engine, "Jupiter")
    assert not any(i.preview_url for i in look(engine, "M57").images)
    assert all(i.preview_url for i in look(engine, "Jupiter").images)
    rows = engine.db.all("SELECT id FROM archive_images WHERE preview_bytes > 0")
    assert {p.stem for p in engine.mast.folder.iterdir()} == {r["id"] for r in rows}


# ---------------------------------------------------------------- my photos


def test_originals_are_never_changed(world: World) -> None:
    engine, _, _, _ = world
    files = [
        add(engine, MICRO, made_up_fits()),
        add(engine, "M42/a.jpg", picture()),
        add(engine, "bad.fits", b"not fits"),
    ]
    os.chmod(files[0], 0o444)
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
    scan(engine)
    ident = engine.my_photos(False).photos[0].id
    engine.photos.tag(ident, "Moon", "x")
    engine.photos.tag(ident, None, None)
    scan(engine)
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in files] == before
    assert sorted(p.name for p in engine.photos.folder.rglob("*") if p.is_file()) == sorted(
        p.name for p in files
    ), "nothing is added either"


def test_folder_name_tags_a_photo(world: World) -> None:
    engine, _, _, _ = world
    add(engine, "messier 42/2026/holiday.png", picture(kind="PNG"))
    add(engine, "misc/holiday.jpg", picture())
    scan(engine)
    photos = {p.file: p for p in engine.my_photos(False).photos}
    tagged = photos["messier 42/2026/holiday.png"]
    assert (tagged.object, tagged.object_from) == ("Orion Nebula", "folder")
    assert tagged.taken_at is None and tagged.credit == "My own photo"
    assert photos["misc/holiday.jpg"].object is None
    assert [p.file for p in engine.my_photos(True).photos] == ["misc/holiday.jpg"]


def test_tags_follow_the_photo(world: World) -> None:
    engine, _, _, _ = world
    path = add(engine, "a.jpg", picture())
    scan(engine)
    (photo,) = engine.my_photos(False).photos
    engine.photos.tag(photo.id, "Moon", None)
    path.rename(engine.photos.folder / "b.jpg")
    scan(engine)
    (moved,) = engine.my_photos(False).photos
    assert (moved.file, moved.object, moved.object_from) == ("b.jpg", "Moon", "you")
    (engine.photos.folder / "b.jpg").unlink()
    scan(engine)
    assert engine.my_photos(False).photos == [] and list(engine.photos.previews.iterdir()) == []
    add(engine, "c.jpg", picture())
    scan(engine)
    assert engine.my_photos(False).photos[0].object == "Moon", "remembered if it comes back"


def test_half_copied_and_damaged_files(world: World) -> None:
    engine, _, _, clock = world
    whole = made_up_fits()
    path = add(engine, MICRO, whole[:3000])
    engine.photos.collect()
    assert engine.my_photos(False).unreadable == [], "still arriving"
    engine.photos.collect()
    assert [p.file for p in engine.my_photos(False).unreadable] == [MICRO]
    path.write_bytes(whole)
    clock.time += timedelta(minutes=1)
    scan(engine)
    data = engine.my_photos(False)
    assert len(data.photos) == 1 and data.unreadable == []


def test_missing_drive_is_not_deleted_photos(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, _, _, _ = world
    add(engine, "M42/a.jpg", picture())
    scan(engine)

    def gone(*_: Any, **__: Any) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr("engine.images.photos.os.walk", gone)
    with pytest.raises(SourceError):
        engine.photos.collect()
    assert len(engine.my_photos(False).photos) == 1


def test_links_are_not_followed(world: World, tmp_path: Path) -> None:
    engine, _, _, _ = world
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(picture())
    engine.photos.folder.mkdir()
    try:
        (engine.photos.folder / "link.jpg").symlink_to(secret)
    except OSError:
        pytest.skip("this computer does not allow links")
    scan(engine)
    assert engine.my_photos(False).photos == []


def test_photo_folder_must_be_separate(tmp_path: Path) -> None:
    for photos in (tmp_path / "data", tmp_path / "data" / "x", tmp_path):
        with pytest.raises(ValueError, match="inside one another"):
            make_config(None, tmp_path, photos={"folder": photos})


# ---------------------------------------------------------------- what files say


def test_real_microobservatory_names(catalogue: Catalogue) -> None:
    """Names seen in its public directory in December 2026."""
    for stem, name in {
        "OrionNebulaM261216044604": "Orion Nebula", "NGC3031M81261221090719": "Bode's Galaxy",
        "AndromedaGal261218021549": "Andromeda Galaxy", "Saturn261221232016": "Saturn",
        "M-51Whirlpoo261220010101": "Whirlpool Galaxy", "SVVul261221021838": None,
        "WASP-12261221054216": None,
    }.items():  # fmt: skip
        facts = Facts()
        from_name(stem, facts, catalogue)
        assert facts.object == name, stem
        assert facts.telescope == "MicroObservatory" and str(facts.taken_at).startswith("2026-12")


@pytest.mark.parametrize(
    "stem", ["IMG201012211234", "DSC_0042", "holiday", "Moon991399999999", "20261221_120000"]
)
def test_other_names_give_no_date(stem: str, catalogue: Catalogue) -> None:
    facts = Facts()
    from_name(stem, facts, catalogue)
    assert facts.taken_at is None and facts.telescope is None


def test_guess_is_careful(catalogue: Catalogue) -> None:
    for text in ("M", "test", "nebula", "Dark-A-", "M31B", "x", ""):
        assert guess(catalogue, text, cut_short=False) is None, text


def test_fits_times(world: World) -> None:
    assert fits_time({"DATE-OBS": "2026-12-02T03:10:00.5"}) == "2026-12-02T03:10:00Z"
    assert fits_time({"DATE-OBS": "2026-12-02", "TIME-OBS": "03:10:00"}) == "2026-12-02T03:10:00Z"
    for header in (
        {"DATE-OBS": "2026-12-02"}, {"DATE-OBS": "02/12/26", "TIME-OBS": "03:10:00"}, {},
        {"DATE-OBS": "2036-12-02T03:10:00"}, {"DATE-OBS": "2026-12-02T03:10:00", "TIMESYS": "TT"},
    ):  # fmt: skip
        assert fits_time(header) is None, "a time is not made up"


def test_camera_times_and_places(world: World) -> None:
    engine, _, _, _ = world
    exif = Image.Exif()
    inner = exif.get_ifd(ExifTags.IFD.Exif)
    inner[ExifTags.Base.DateTimeOriginal] = "2026:07:01 23:30:00"
    exif.get_ifd(ExifTags.IFD.GPSInfo)[ExifTags.GPS.GPSLatitude] = (12.0, 34.0, 56.0)
    exif[ExifTags.Base.Model] = "EOS 80D"
    add(engine, "summer.jpg", picture(exif=exif.tobytes()))
    inner[ExifTags.Base.OffsetTimeOriginal] = "+02:00"
    add(engine, "abroad.jpg", picture((61, 40), exif=exif.tobytes()))
    scan(engine)
    photos = {p.file: p for p in engine.my_photos(False).photos}
    assert photos["summer.jpg"].taken_at == datetime(2026, 7, 1, 22, 30, tzinfo=UTC), "UK summer"
    assert photos["abroad.jpg"].taken_at == datetime(2026, 7, 1, 21, 30, tzinfo=UTC)
    assert photos["summer.jpg"].instrument == "EOS 80D"
    shown = Image.open(engine.image_preview(photos["summer.jpg"].id))
    assert not shown.getexif(), "the copy gives away no place"
    assert "12" not in str(photos["summer.jpg"].model_dump(include={"credit", "object_text"}))


def test_known_telescopes() -> None:
    assert known_telescope("COAST") == known_telescope("telescope.org") == "telescope.org"
    assert known_telescope("Coastal Observatory") is None and known_telescope(None) is None


# ---------------------------------------------------------------- pictures


def test_fits_is_the_right_way_up() -> None:
    header, shown = preview.read_fits(gzip.compress(made_up_fits(OBJECT="M57")))
    data = np.asarray(shown)
    y, x = np.unravel_index(int(data.argmax()), data.shape)
    assert header["OBJECT"] == "M57" and data.shape == (60, 80)
    assert y < 15 and x < 15, "row 50 of 60, counted from the bottom, is near the top"


def test_white_edges_are_trimmed() -> None:
    small = preview.shrink(preview.open_picture(white_edged_jpeg()), trim=True)
    width, height = Image.open(io.BytesIO(small)).size
    assert abs(width - 500) < 20 and abs(height - 400) < 20


def test_odd_pictures() -> None:
    for kind in ("PNG", "GIF", "TIFF"):
        assert preview.shrink(preview.open_picture(picture(kind=kind))).startswith(b"\xff\xd8")
    deep = io.BytesIO()
    Image.fromarray((np.arange(2400).reshape(40, 60) * 20).astype("u2")).save(deep, "PNG")
    seen = np.asarray(Image.open(io.BytesIO(preview.shrink(preview.open_picture(
        deep.getvalue())))))  # fmt: skip
    assert seen.min() < 20 and seen.max() > 235, "16-bit pictures are not all white"
    big = preview.shrink(preview.open_picture(picture((5000, 3000))))
    assert Image.open(io.BytesIO(big)).size == (1600, 960)


@pytest.mark.parametrize(
    "bad", [b"", b"x" * 99, picture()[:300], picture(kind="PNG")[:80], b"%!PS-Adobe-3.0 EPSF"]
)
def test_damaged_pictures(bad: bytes) -> None:
    with pytest.raises(ValueError):
        preview.shrink(preview.open_picture(bad))


def test_enormous_pictures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "MOST_PIXELS", 1000)
    monkeypatch.setattr(preview, "MOST_BYTES", 100_000)
    with pytest.raises(ValueError, match="too many"):
        preview.open_picture(picture(kind="PNG"))
    with pytest.raises(ValueError, match="too many"):
        preview.read_fits(made_up_fits())
    with pytest.raises(ValueError, match="too large"):
        preview.read_fits(gzip.compress(bytes(200_000)))


# ---------------------------------------------------------------- the API


def test_api(world: World) -> None:
    engine, _, _, _ = world
    add(engine, "a.jpg", picture())
    scan(engine)
    client = TestClient(create_app(engine), base_url="http://127.0.0.1")
    (photo,) = client.get(f"{PREFIX}/archive/photos?untagged=true").json()["data"]["photos"]
    path = f"{PREFIX}/archive/photos/{photo['id']}/tag"
    reply = client.post(path, json={"object": "m 57", "telescope": "telescope.org"}).json()["data"]
    assert (reply["object"], reply["object_from"]) == ("Ring Nebula", "you")
    assert "non-commercial" in reply["licence"]
    assert client.get(f"{PREFIX}/archive/photos?untagged=true").json()["data"]["photos"] == []
    look(engine, "M57")
    images = client.get(f"{PREFIX}/archive/images?object=M57").json()["data"]["images"]
    assert images[0]["origin"] == "mine" and len(images) > 1
    for image in images[:2]:
        shown = client.get(image["preview_url"])
        assert shown.headers["content-type"] == "image/jpeg" and shown.content[:2] == b"\xff\xd8"

    form = client.post(path, content='{"object": "Moon"}', headers={"Content-Type": "text/plain"})
    assert form.status_code == 400, "another web page cannot do this"
    assert client.post(path, content='{"object": "Moon"}').status_code == 400
    assert client.post(path, json={"object": "Jupitr"}).status_code == 404
    assert client.post(path, json={"colour": 1}).status_code == 400
    missing = client.post(f"{PREFIX}/archive/photos/photo_x/tag", json={})
    assert missing.json()["error"]["code"] == "photo_not_found"
    assert client.get(f"{PREFIX}/archive/images/img_none/preview").status_code == 404
    assert client.get(f"{PREFIX}/archive/images/..%2F..%2Fengine/preview").status_code == 404
    assert client.get(f"{PREFIX}/archive/images").status_code == 400
    undone = client.post(path, json={}).json()["data"]
    assert undone["object"] is None
