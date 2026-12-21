"""The owner's own photos: one folder, watched and only ever read."""

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from engine import clock
from engine.astro.catalogue import Catalogue
from engine.collectors.base import Collector, SourceError
from engine.config import Config
from engine.images import facts as f
from engine.images.preview import MOST_BYTES, open_picture, read_fits, shrink
from engine.store.db import Database

log = logging.getLogger(__name__)
PICTURES = (".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff")
FITS = (".fits", ".fit", ".fts", ".fits.gz", ".fit.gz", ".fts.gz")
MOST_FILES = 20_000
BATCH = 25  # files read in one check
RETRY = timedelta(minutes=10)


def ending(name: str) -> str | None:
    lower = name.casefold()
    return next((e for e in (*FITS, *PICTURES) if lower.endswith(e)), None)


class PhotoFolder(Collector):
    name = "my_photos"
    title = "My photo folder"
    interval = timedelta(minutes=1)

    def __init__(
        self, db: Database, client: httpx.Client, config: Config, catalogue: Catalogue
    ) -> None:
        super().__init__(db, client, enabled=config.photos.enabled)
        self.folder = config.photos.folder
        self.previews = config.storage.data_dir / "photo_previews"
        self.zone = config.location.time_zone
        self.catalogue = catalogue
        self.stop = threading.Event()
        self._sizes: dict[str, tuple[int, float]] = {}  # as they were at the last check

    def fetch(self, _: str = "") -> tuple[set[str], list[tuple[str, os.stat_result]]]:
        """Every photo in the folder, and those that are new or changed and finished copying."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            found = dict(self._walk())
        except OSError as exc:
            # A drive that is unplugged is not the same as photos that were deleted.
            raise SourceError(f"the photo folder cannot be read: {exc.strerror}") from exc
        known = {r["file"]: r for r in self.db.all("SELECT * FROM photo_files")}
        if known and not found and not any(self.folder.iterdir()):
            log.warning("my_photos: the photo folder is now empty")
        new = []
        for file, stat in found.items():
            old = known.get(file)
            same = old and (old["bytes"], old["modified"]) == (stat.st_size, stat.st_mtime)
            if same and old and old["problem"]:
                # It may have been caught half copied. Look again for a while.
                added = clock.parse(old["seen_at"])
                same = added is None or clock.now() - added > RETRY
            if not same and self._sizes.get(file) == (stat.st_size, stat.st_mtime):
                new.append((file, stat))
        self._sizes = {k: (s.st_size, s.st_mtime) for k, s in found.items()}
        return set(found), new[:BATCH]

    def _walk(self) -> Iterator[tuple[str, os.stat_result]]:
        count = 0
        for root, folders, files in os.walk(self.folder, onerror=self._fail, followlinks=False):
            folders[:] = [d for d in folders if not d.startswith(".")]
            for name in files:
                path = Path(root) / name
                if name.startswith(".") or not ending(name) or path.is_symlink():
                    continue
                count += 1
                if count > MOST_FILES:
                    raise SourceError(f"the photo folder has more than {MOST_FILES} photos")
                try:
                    yield path.relative_to(self.folder).as_posix(), path.stat()
                except FileNotFoundError:
                    continue  # removed while we were looking

    @staticmethod
    def _fail(exc: OSError) -> None:
        raise exc

    def parse(self, raw: Any) -> Any:
        found, new = raw
        rows: list[tuple[str, os.stat_result, str | None, f.Facts | None, str | None]] = []
        for file, stat in new:
            if self.stop.is_set():
                break
            try:
                rows.append((file, stat, *self._read(file, stat.st_size), None))
            except (ValueError, OSError, MemoryError) as exc:
                log.warning("my_photos: could not read %s: %s", file, exc)
                rows.append((file, stat, None, None, str(exc) or type(exc).__name__))
        return found, rows

    def _read(self, file: str, size: int) -> tuple[str, f.Facts]:
        if size > MOST_BYTES:
            raise ValueError(f"larger than {MOST_BYTES // 1_000_000} MB")
        path = self.folder / file
        with path.open("rb") as handle:
            body = handle.read(MOST_BYTES + 1)
        ident = "photo_" + hashlib.sha256(body).hexdigest()[:24]
        facts = f.Facts()
        kind = ending(file) or ""
        if kind in FITS:
            header, picture = read_fits(body)
            f.from_fits(header, facts)
        else:
            picture = open_picture(body)
            f.from_picture(picture, self.zone, facts)
        if facts.object_text and (obj := f.guess(self.catalogue, facts.object_text,
                                                 cut_short=False)):  # fmt: skip
            facts.object, facts.object_from = obj.name, "file"
        f.from_name(path.name[: -len(kind)], facts, self.catalogue)
        # A folder's name is the owner's own choice, so it beats what the file says.
        for part in reversed(Path(file).parts[:-1]):
            if chosen := self.catalogue.find(part):
                facts.object, facts.object_from = chosen.name, "folder"
                break
        self.previews.mkdir(parents=True, exist_ok=True)
        target = self.preview(ident)
        part_file = target.with_suffix(".part")
        part_file.write_bytes(shrink(picture))
        os.replace(part_file, target)
        return ident, facts

    def preview(self, ident: str) -> Path:
        """Only called with IDs we made, or found in the database."""
        return self.previews / f"{ident}.jpg"

    def store(self, result: Any) -> None:
        found, rows = result
        now = clock.iso(clock.now())
        with self.db.transaction() as db:
            for file, stat, ident, facts, problem in rows:
                old = db.execute(
                    "SELECT bytes, modified, seen_at FROM photo_files WHERE file = ?", (file,)
                ).fetchone()
                same = old and (old["bytes"], old["modified"]) == (stat.st_size, stat.st_mtime)
                db.execute(
                    "INSERT OR REPLACE INTO photo_files VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (file, stat.st_size, stat.st_mtime, ident, problem,
                     json.dumps(facts.as_dict()) if facts else None,
                     old["seen_at"] if old and same else now),
                )  # fmt: skip
            for row in db.execute("SELECT file FROM photo_files").fetchall():
                if row["file"] not in found:
                    db.execute("DELETE FROM photo_files WHERE file = ?", (row["file"],))
        held = {
            r["photo_id"]
            for r in self.db.all("SELECT DISTINCT photo_id FROM photo_files")
            if r["photo_id"]
        }
        if self.previews.is_dir():
            for path in self.previews.glob("photo_*.jpg"):
                if re.fullmatch(r"photo_[0-9a-f]{24}", path.stem) and path.stem not in held:
                    path.unlink(missing_ok=True)

    # ---- for the API

    def all(self) -> list[dict[str, Any]]:
        """Each photo once, newest first, with the owner's own tag on top of what the file says."""
        rows = self.db.all(
            "SELECT p.photo_id, min(p.file) AS file, p.details, t.photo_id AS tagged, "
            "t.object, t.telescope FROM photo_files p LEFT JOIN photo_tags t USING (photo_id) "
            "WHERE p.photo_id IS NOT NULL GROUP BY p.photo_id"
        )
        out = []
        for row in rows:
            photo = {"id": row["photo_id"], "file": row["file"], **json.loads(row["details"])}
            if row["tagged"]:
                if row["object"]:
                    photo["object"], photo["object_from"] = row["object"], "you"
                if row["telescope"]:
                    photo["telescope"] = row["telescope"]
            out.append(photo)
        return sorted(out, key=lambda p: (p["taken_at"] or "", p["file"]), reverse=True)

    def problems(self) -> list[tuple[str, str]]:
        rows = self.db.all("SELECT file, problem FROM photo_files WHERE problem IS NOT NULL")
        return [(r["file"], r["problem"]) for r in rows]

    def tag(self, ident: str, obj: str | None, telescope: str | None) -> bool:
        """Remember what the owner says it is. None for both takes the tag away."""
        with self.db.transaction() as db:
            if not db.execute("SELECT 1 FROM photo_files WHERE photo_id = ?", (ident,)).fetchone():
                return False
            if obj is None and telescope is None:
                db.execute("DELETE FROM photo_tags WHERE photo_id = ?", (ident,))
            else:
                db.execute(
                    "INSERT OR REPLACE INTO photo_tags VALUES (?, ?, ?, ?)",
                    (ident, obj, telescope, clock.iso(clock.now())),
                )
        return True
