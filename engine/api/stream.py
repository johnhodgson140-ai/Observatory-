"""Live updates as Server-Sent Events.

Every change is numbered in the database, and that number is the SSE id. A browser that lost its
connection sends the last id it saw, and gets everything after it.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator

from engine import clock
from engine.api.models import SourceHealth
from engine.service import Engine

POLL = 1.0
HEARTBEAT = 20.0


def message(name: str, data: str, ident: int | None = None) -> str:
    head = f"id: {ident}\n" if ident is not None else ""
    return f"{head}event: {name}\ndata: {data}\n\n"


def _status(engine: Engine) -> dict[str, SourceHealth]:
    return {s.name: s for s in engine.source_health()}


async def stream(
    engine: Engine, last_id: int | None, poll: float = POLL, heartbeat: float = HEARTBEAT
) -> AsyncIterator[str]:
    newest = await asyncio.to_thread(engine.events.newest_seq)
    seen = newest if last_id is None or not 0 <= last_id <= newest else last_id
    status = await asyncio.to_thread(_status, engine)
    beat = time.monotonic()
    # Sent at once, so the UI knows that the connection works.
    yield message("heartbeat", json.dumps({"time": clock.iso(clock.now())}))
    while not engine.stopping:
        for change in await asyncio.to_thread(engine.events.changes_after, seen):
            seen = change.seq
            yield message(f"event.{change.kind}", change.event.model_dump_json(), change.seq)
        fresh = await asyncio.to_thread(_status, engine)
        for name, now in fresh.items():
            if now.status != status[name].status:
                yield message("source.status", now.model_dump_json())
        status = fresh
        if time.monotonic() - beat >= heartbeat:
            beat = time.monotonic()
            yield message("heartbeat", json.dumps({"time": clock.iso(clock.now())}))
        await asyncio.sleep(poll)
