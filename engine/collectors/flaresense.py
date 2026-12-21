"""FlareSense: fetches the model once, then has a separate program look at each new spectrum."""

import hashlib
import importlib.util
import json
import logging
import math
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from engine import clock
from engine.collectors.base import Collector, Health, SourceError, request
from engine.config import Config
from engine.store.db import Database

log = logging.getLogger(__name__)
# Pinned to one version of the model. A changed file is refused.
REVISION = "bb7baa72f35e9d9d5f6d7d290452838b380c2782"
MODEL_URL = f"https://huggingface.co/i4ds/flaresense-v2/resolve/{REVISION}/model.ckpt"
MODEL_SHA256 = "a2a99b737916743ec3bce6f3a0faf05f519063298c0d32f2c5fbf43fe1b195e3"
MODEL_BYTES = 85_287_542
VERSION = f"flaresense-v2@{REVISION[:8]}"
NOT_INSTALLED = "The burst detector is not installed. See README.md"
BATCH = 100
TIME_LIMIT = 600  # seconds for one batch
COMMAND = [sys.executable, "-m", "engine.radio.detector"]


@dataclass(frozen=True)
class Verdict:
    ident: str
    score: float | None  # None when the file could not be judged


def installed() -> bool:
    return all(importlib.util.find_spec(name) for name in ("torch", "torchvision"))


def environment() -> dict[str, str]:
    """The program gets no account keys."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("GCN_")}


class FlareSense(Collector):
    name = "flaresense"
    title = "FlareSense radio burst detector"
    interval = None

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        config: Config,
        original: Callable[[str], Path],
        use: Callable[[list[str]], None],
        *,
        command: list[str] | None = None,
    ) -> None:
        super().__init__(db, client, enabled=config.sources.flaresense)
        self.original = original
        self.use = use
        self.threshold = config.alerts.minimum_radio_score
        self.command = command or COMMAND
        self.ready = command is not None or installed()
        self.model = config.storage.data_dir / "models" / f"flaresense-v2-{REVISION[:8]}.ckpt"

    @property
    def on(self) -> bool:
        return self.enabled and self.ready

    def health(self) -> Health:
        health = super().health()
        if self.enabled and not self.ready:
            return replace(health, status="off", last_error=NOT_INSTALLED, next_check=None)
        return health

    def waiting(self) -> list[Any]:
        return self.db.all(
            "SELECT id, name FROM spectrograms WHERE burst_check = 'waiting' "
            "ORDER BY started_at LIMIT ?",
            BATCH,
        )

    def fetch(self, _: str = "") -> tuple[list[str], str]:
        """Returns the IDs asked about and what the program printed."""
        jobs = self.waiting()
        if not jobs:
            return [], ""
        self._get_model()
        lines = "".join(
            json.dumps({"id": j["id"], "name": j["name"], "path": str(self.original(j["id"]))})
            + "\n"
            for j in jobs
        )
        try:
            done = subprocess.run(  # noqa: S603 - our own program with fixed arguments
                [*self.command, str(self.model.resolve())],
                input=lines, capture_output=True, text=True, encoding="utf-8",
                timeout=TIME_LIMIT, env=environment(), check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired as exc:
            raise SourceError(f"the detector took more than {TIME_LIMIT} seconds") from exc
        except OSError as exc:
            raise SourceError(f"the detector could not be started: {exc}") from exc
        if done.returncode != 0:
            log.warning("flaresense stopped with: %s", done.stderr[-2000:])
            raise SourceError(f"the detector crashed (code {done.returncode}). See the log")
        return [j["id"] for j in jobs], done.stdout

    def _get_model(self) -> None:
        if self.model.exists():
            return
        self.model.parent.mkdir(parents=True, exist_ok=True)
        log.info("fetching the FlareSense model (85 MB), once")
        part = self.model.with_suffix(".part")
        try:
            # Hugging Face passes downloads on to its storage servers.
            request(
                self.client, MODEL_URL, max_bytes=MODEL_BYTES, to_file=part,
                max_seconds=1800, timeout=60, follow=True,
            )  # fmt: skip
            with part.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != MODEL_SHA256:
                raise SourceError("the model file is not the expected one, so it was thrown away")
            os.replace(part, self.model)
        finally:
            part.unlink(missing_ok=True)

    def parse(self, raw: Any) -> list[Verdict]:
        asked, printed = raw
        verdicts = {}
        try:
            for line in printed.splitlines():
                answer = json.loads(line)
                score = answer.get("score")
                if score is not None:
                    score = float(score)
                    if not math.isfinite(score) or not 0 <= score <= 1:
                        raise ValueError("score outside 0 to 1")
                else:
                    log.warning("flaresense: %s: %s", answer["id"], answer.get("error"))
                verdicts[answer["id"]] = Verdict(answer["id"], score)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SourceError("the detector gave an answer that makes no sense") from exc
        if set(verdicts) != set(asked):
            raise SourceError("the detector did not answer for every picture")
        return list(verdicts.values())

    def store(self, result: list[Verdict]) -> None:
        with self.db.transaction() as db:
            for verdict in result:
                state = "failed"
                if verdict.score is not None:
                    state = "burst" if verdict.score >= self.threshold else "no_burst"
                db.execute(
                    "UPDATE spectrograms SET burst_check = ?, score = ?, detector = ? WHERE id = ?",
                    (state, verdict.score, VERSION, verdict.ident),
                )
        self.use([v.ident for v in result])

    def check_new(self, stop: threading.Event) -> None:
        """Look at everything that is waiting. A failure is logged and tried again later."""
        try:
            while self.on and self.waiting() and not stop.is_set():
                self.collect()
        except SourceError as exc:
            log.info("spectra are waiting for the detector: %s (%s)", exc, clock.iso(clock.now()))
