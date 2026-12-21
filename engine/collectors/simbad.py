"""SIMBAD name lookup, for objects outside the built-in list. Only runs when asked."""

import json
import math
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from engine import clock
from engine.collectors.base import Collector, SourceError, download

# The main site first, then the two mirrors that CDS itself recommends.
SERVERS = ("simbad.cds.unistra.fr", "simbad.cfa.harvard.edu", "simbad.idia.ac.za")
MAX_BYTES = 200_000
KEEP_MISSING = timedelta(days=1)
QUERY = """SELECT TOP 1 b.main_id, b.ra, b.dec, b.pmra, b.pmdec, b.otype_txt, f.V
FROM basic AS b JOIN ident AS i ON i.oidref = b.oid
LEFT JOIN allfluxes AS f ON f.oidref = b.oid
WHERE i.id = '{name}' OR i.id = 'NAME {name}'"""


class SimbadObject(BaseModel):
    main_id: str = Field(min_length=1, max_length=200)
    ra: float = Field(ge=0, lt=360)
    dec: float = Field(ge=-90, le=90)
    pmra: float | None = None
    pmdec: float | None = None
    otype_txt: str | None = Field(None, max_length=50)
    magnitude: float | None = None


class SimbadCollector(Collector):
    name = "simbad"
    title = "SIMBAD name lookup (CDS, Strasbourg)"

    def lookup(self, name: str) -> SimbadObject | None:
        """The object, or None if SIMBAD does not know the name. Raises SourceError."""
        row = self.db.one("SELECT * FROM simbad_cache WHERE query = ?", self._key(name))
        if row:
            fetched = clock.parse(row["fetched_at"])
            if row["found"] or (fetched and clock.now() - fetched < KEEP_MISSING):
                return self.parse(row["raw"])
        found: SimbadObject | None = self.collect(name)
        return found

    def fetch(self, request: str) -> str:
        query = QUERY.format(name=" ".join(request.split()).replace("'", "''"))
        params = {"request": "doQuery", "lang": "ADQL", "format": "json", "query": query}
        problems: list[str] = []
        blocked = 0
        waits: list[timedelta] = []
        for server in SERVERS:
            try:
                url = f"https://{server}/simbad/sim-tap/sync"
                body = download(self.client, url, max_bytes=MAX_BYTES, params=params, timeout=6)
                text = body.decode("utf-8")
                found = self.parse(text)
            except (SourceError, UnicodeDecodeError) as exc:
                problems.append(str(exc))
                if isinstance(exc, SourceError):
                    blocked += exc.blocked
                    if exc.retry_after:
                        waits.append(exc.retry_after)
                    if exc.blocked:
                        break
                continue
            self._remember(request, server, text, found is not None)
            return text
        raise SourceError(
            "; ".join(problems), blocked=blocked > 0, retry_after=max(waits, default=None)
        )

    @staticmethod
    def _key(name: str) -> str:
        return " ".join(name.casefold().split())

    def _remember(self, name: str, server: str, text: str, found: bool) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO simbad_cache VALUES (?, ?, ?, ?, ?)",
                (self._key(name), clock.iso(clock.now()), server, text, found),
            )

    def parse(self, raw: Any) -> SimbadObject | None:
        try:
            table = json.loads(raw)
            columns = [c["name"] for c in table["metadata"]]
            rows = table["data"]
            if not rows:
                return None
            values = dict(zip(columns, rows[0], strict=True))
            values = {
                k: None if isinstance(v, float) and not math.isfinite(v) else v
                for k, v in values.items()
            }
            return SimbadObject.model_validate({**values, "magnitude": values.get("V")})
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            raise SourceError("SIMBAD sent a reply that could not be understood") from exc
