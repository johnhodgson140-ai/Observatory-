"""PDF reports. Everything in one comes from the event log, except the part marked as from an AI."""

import io
import logging
import queue
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from matplotlib import get_data_path
from PIL import Image as Picture
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from engine import clock
from engine.api import models as m
from engine.collectors.sdo import CREDIT, TITLES
from engine.errors import ApiError
from engine.jarvis.check import with_status
from engine.jarvis.evidence import Desk, event_evidence

log = logging.getLogger(__name__)
MOST_EVENTS = 200  # in each part
LONGEST = timedelta(days=366)
INK, QUIET = colors.HexColor("#1b1f24"), colors.HexColor("#5b6470")


@dataclass(frozen=True)
class Shown:
    path: Path
    caption: str
    credit: str


class Reports:
    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.folder: Path = engine.config.storage.data_dir / "reports"
        self._waiting: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def _tidy(self) -> None:
        """Work that was cut off by a restart is never going to finish."""
        with self.engine.db.transaction() as db:
            db.execute(
                "UPDATE reports SET status = 'failed', message = 'The engine stopped before it was "
                "finished. Ask for it again.' WHERE status = 'pending'"
            )

    # ---- asked by the API

    def create(
        self, title: str | None, since: datetime, until: datetime, *, explain: bool
    ) -> m.ReportData:
        if since >= until or until - since > LONGEST:
            message = "`since` must be before `until`, and at most 366 days before it."
            raise ApiError(400, "bad_request", message)
        if explain and not self.engine.jarvis.enabled:
            message = "Jarvis is turned off, so it cannot explain. Ask without `explain`."
            raise ApiError(503, "jarvis_off", message)
        ident = f"rep_{secrets.token_hex(8)}"
        title = " ".join((title or "").split()) or f"{day(since)} to {day(until)}"
        with self.engine.db.transaction() as db:
            db.execute(
                "INSERT INTO reports VALUES (?, ?, 'pending', ?, ?, ?, ?, NULL)",
                (ident, title, clock.iso(clock.now()), clock.iso(since), clock.iso(until), explain),
            )
        self._waiting.put(ident)
        return self.get(ident)

    def get(self, ident: str) -> m.ReportData:
        row = self.engine.db.one("SELECT * FROM reports WHERE id = ?", ident)
        if row is None:
            raise ApiError(404, "report_not_found", f"There is no report '{ident}'.")
        return self._read(row)

    def all(self) -> list[m.ReportData]:
        rows = self.engine.db.all("SELECT * FROM reports ORDER BY created_at DESC, id LIMIT 200")
        return [self._read(r) for r in rows]

    def file(self, ident: str) -> Path:
        report = self.get(ident)  # only an ID from the database becomes a path
        path = self.folder / f"{report.id}.pdf"
        if report.status != "ready" or not path.exists():
            raise ApiError(404, "report_not_found", "That report has no PDF yet.")
        return path

    @staticmethod
    def _read(row: Any) -> m.ReportData:
        ready = row["status"] == "ready"
        return m.ReportData(
            id=row["id"], title=row["title"], status=row["status"],
            created_at=datetime.fromisoformat(row["created_at"]),
            since=datetime.fromisoformat(row["since"]),
            until=datetime.fromisoformat(row["until"]), message=row["message"],
            pdf_url=f"/api/v1/reports/{row['id']}.pdf" if ready else None,
        )  # fmt: skip

    # ---- in the background

    def start(self) -> None:
        self._tidy()
        self._thread = threading.Thread(target=self._work, name="reports", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._waiting.put(None)
        if self._thread:
            self._thread.join(timeout=5)

    def _work(self) -> None:
        while (ident := self._waiting.get()) is not None and not self.engine.stopping:
            self.make(ident)

    def make(self, ident: str) -> None:
        row = self.engine.db.one("SELECT * FROM reports WHERE id = ?", ident)
        report = self._read(row)
        status, message = "ready", None
        try:
            body, message = self._build(report, bool(row["explain"]))
            self.folder.mkdir(parents=True, exist_ok=True)
            part = self.folder / f"{ident}.part"
            part.write_bytes(body)
            part.replace(self.folder / f"{ident}.pdf")
        except Exception:
            log.exception("report %s could not be made", ident)
            status, message = "failed", "It could not be made. The engine's log has the reason."
        if self.engine.stopping:
            return
        with self.engine.db.transaction() as db:
            db.execute(
                "UPDATE reports SET status = ?, message = ? WHERE id = ?", (status, message, ident)
            )

    # ---- the contents

    def _events(self, report: m.ReportData, status: str) -> tuple[list[m.Event], bool]:
        found, more = self.engine.events.page(
            since=report.since, until=report.until, status=status, limit=MOST_EVENTS
        )
        return found, more is not None

    def _pictures(self, report: m.ReportData, events: list[m.Event]) -> Iterator[Shown]:
        """Pictures from inside the time range, each with its own date and credit."""
        engine, since, until = self.engine, clock.iso(report.since), clock.iso(report.until)
        for wavelength in engine.sun_images.wavelengths:
            image = engine.sun_images.newest_between(wavelength, report.since, report.until)
            if image:
                when = "published" if image.published_at else "fetched"
                at = stamp(image.published_at or image.fetched_at)
                caption = f"The Sun, {TITLES[wavelength]}. Picture {when} {at}."
                yield Shown(image.path, caption, CREDIT)
        wanted = [
            place["spectrogram_id"]
            for e in events if e.type == "solar_radio_burst"
            for place in e.details.get("found_by", [])
        ][:4]  # fmt: skip
        for ident in wanted:
            row = engine.db.one("SELECT * FROM spectrograms WHERE id = ?", ident)
            if row:
                start = clock.parse(row["started_at"])
                yield Shown(
                    engine.radio.paths(row["id"])[1],
                    f"Solar radio spectrum from {row['station']}, starting {stamp(start)}.",
                    "e-CALLISTO, Institute for Data Science FHNW Brugg/Windisch, Switzerland",
                )
        photos = [
            p for p in engine.my_photos(False).photos
            if p.taken_at and since <= clock.iso(p.taken_at) < until
        ]  # fmt: skip
        for p in photos[:6]:
            what = p.object or "something not yet named"
            yield Shown(
                engine.photos.preview(p.id),
                f"My photo of {what}, taken {stamp(p.taken_at)}.",
                p.credit + (f". {p.licence}" if p.licence else ""),
            )

    def _explanation(self, events: list[m.Event]) -> tuple[list[tuple[str, str]], str]:
        """Checked sentences with their sources, or why there are none."""
        if not events:
            return [], "There were no events to explain."
        desk = Desk(self.engine, "")
        try:
            claims = self.engine.jarvis.explain([event_evidence(desk, e) for e in events[:40]])
        except ApiError as exc:
            return [], f"Not included. {exc.message}"
        if not claims:
            return [], "Nothing that the AI wrote was supported by the events, so it was left out."
        return [
            (with_status(text, cited), "; ".join(e.title for e in cited)) for text, cited in claims
        ], ""

    def _build(self, report: m.ReportData, explain: bool) -> tuple[bytes, str | None]:
        page = Page(report.title)
        parts = {s: self._events(report, s) for s in ("confirmed", "candidate", "retracted")}
        events = [e for found, _ in parts.values() for e in found]
        page.title(report.title)
        page.note(f"From {stamp(report.since)} to {stamp(report.until)}. All times are UTC.")
        page.note(f"Made {stamp(report.created_at)} by a private observatory engine.")
        page.text(
            "This report has what the engine collected while it was running. It is not a full "
            "record of what happened."
        )
        for status, heading, meaning in (
            ("confirmed", "Confirmed", "An official source reported or confirmed each of these."),
            ("candidate", "Candidates: not confirmed",
             "Found by a detector, an automatic alert or a forecast. Some will be wrong."),
            ("retracted", "Withdrawn", "Its own source took each of these back."),
        ):  # fmt: skip
            found, more = parts[status]
            if status == "retracted" and not found:
                continue
            page.heading(heading)
            page.note(meaning if found else "None in this time range.")
            for e in found:
                page.event(e)
            if more:
                page.note(f"There were more. Only the newest {MOST_EVENTS} are shown.")
        page.heading("Pictures")
        shown = [p for p in self._pictures(report, events) if page.picture(p)]
        if not shown:
            page.note("None in this time range.")
        page.heading("AI explanation")
        message = None
        if explain:
            claims, message = self._explanation(events)
            page.note(
                message
                or f"Written by an AI ({self.engine.jarvis.name}) from the events above, and "
                "checked against them. It can still be wrong. The events above are the record."
            )
            for text, sources in claims:
                page.text(text)
                page.note(f"From: {sources}")
        else:
            page.note("Not asked for.")
        self._gaps(page)
        page.heading("Sources and credits")
        credits = {f"{e.source}: {e.source_url}" if e.source_url else e.source for e in events}
        for credit in sorted(credits | {p.credit for p in shown}):
            page.text(credit)
        return page.finish(), message or None

    def _gaps(self, page: "Page") -> None:
        page.heading("What may be missing")
        troubled = [
            h for h in self.engine.source_health() if h.status in ("error", "blocked", "off")
        ]
        page.note("Sources with a problem when this report was made:" if troubled else
                  "Every source was working when this report was made.")  # fmt: skip
        for h in troubled:
            last = f"last worked {stamp(h.last_success)}" if h.last_success else "has never worked"
            page.text(f"{h.title}: {'turned off' if h.status == 'off' else last}")


def day(at: datetime) -> str:
    return f"{at.astimezone(UTC):%d %B %Y}".lstrip("0")


def stamp(at: datetime | None) -> str:
    return f"{day(at)}, {at.astimezone(UTC):%H:%M} UTC" if at else "at an unknown time"


class Page:
    """Lays out the PDF. All text goes through escape, so nothing in it can act as markup."""

    def __init__(self, title: str) -> None:
        fonts = Path(get_data_path()) / "fonts" / "ttf"
        for name, file in (("Body", "DejaVuSans.ttf"), ("Bold", "DejaVuSans-Bold.ttf")):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, fonts / file))
        self._name = title
        self._parts: list[Flowable] = []
        base = ParagraphStyle("body", fontName="Body", fontSize=9.5, leading=14, textColor=INK,
                              spaceAfter=4)  # fmt: skip
        self._styles = {
            "body": base,
            "note": ParagraphStyle("note", base, fontSize=8, leading=11.5, textColor=QUIET),
            "title": ParagraphStyle("title", base, fontName="Bold", fontSize=19, leading=25),
            "heading": ParagraphStyle("heading", base, fontName="Bold", fontSize=13, leading=18,
                                      spaceBefore=14, keepWithNext=1),
            "event": ParagraphStyle("event", base, fontName="Bold", spaceBefore=6, spaceAfter=1),
        }  # fmt: skip

    def _p(self, text: str, style: str) -> Paragraph:
        return Paragraph(escape(text), self._styles[style])

    def title(self, text: str) -> None:
        self._parts.append(self._p(text, "title"))

    def heading(self, text: str) -> None:
        self._parts.append(self._p(text, "heading"))

    def text(self, text: str) -> None:
        self._parts.append(self._p(text, "body"))

    def note(self, text: str) -> None:
        self._parts.append(self._p(text, "note"))

    def event(self, e: m.Event) -> None:
        at = e.peak_at or e.started_at
        where = f"{stamp(at)}. " if at else ""
        link = f" {e.source_url}" if e.source_url else ""
        self._parts.append(
            KeepTogether([
                self._p(e.title, "event"), self._p(e.summary, "body"),
                self._p(f"{where}Source: {e.source}.{link} ({e.id})", "note"),
            ])
        )  # fmt: skip

    def picture(self, shown: Shown) -> bool:
        try:
            with Picture.open(shown.path) as opened:
                opened.thumbnail((1400, 1400))
                body = io.BytesIO()
                opened.convert("RGB").save(body, "JPEG", quality=85)
        except (OSError, ValueError):
            return False  # it has been tidied away since
        width, height = ImageReader(body).getSize()
        scale = min(150 * mm / width, 100 * mm / height)
        body.seek(0)
        self._parts.append(
            KeepTogether([
                Image(body, width * scale, height * scale), Spacer(1, 2 * mm),
                self._p(shown.caption, "body"), self._p(f"Credit: {shown.credit}", "note"),
                Spacer(1, 4 * mm),
            ])
        )  # fmt: skip
        return True

    def finish(self) -> bytes:
        out = io.BytesIO()

        def footer(canvas: Any, document: Any) -> None:
            canvas.setFont("Body", 7.5)
            canvas.setFillColor(QUIET)
            canvas.drawRightString(A4[0] - 20 * mm, 11 * mm, f"Page {document.page}")

        SimpleDocTemplate(
            out, pagesize=A4, title=self._name, author="Observatory engine",
            leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
        ).build(self._parts, onFirstPage=footer, onLaterPages=footer)  # fmt: skip
        return out.getvalue()
