"""NASA GCN: cosmic alerts that arrive by themselves over a lasting connection (Kafka).

GCN asks for one client that stays connected, not many short ones. The client reconnects by
itself. It is only closed here if NASA cannot give it a key, because it would ask again every
10 seconds.
"""

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx

from engine import clock
from engine.collectors.base import Collector, Health, SourceError
from engine.config import Config
from engine.events.cosmic import TOPICS, Notice, read_notice
from engine.keys import Keys
from engine.store.db import Database

log = logging.getLogger(__name__)
HEARTBEAT = "gcn.heartbeat"  # sent about once a second, to show the connection works
SILENCE = 180.0  # seconds
MAX_BYTES = 5_000_000  # GCN allows about 4 MB
NO_ACCOUNT = "No NASA GCN account in .env yet. See README.md"
REFUSED = re.compile(r"invalid_client|unauthorized_client|invalid_grant|access_denied")
TOO_OFTEN = re.compile(r"rate limit", re.IGNORECASE)


class GcnCollector(Collector):
    name = "nasa_gcn"
    title = "NASA GCN cosmic alerts"

    def __init__(
        self,
        db: Database,
        client: httpx.Client,
        config: Config,
        keys: Keys,
        use: Callable[[Notice], Any],
        options: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(db, client, enabled=config.sources.gcn)
        self.topics = [TOPICS[name] for name in config.alerts.cosmic]
        self.keys = keys
        self.use = use
        self.options = options or {}  # tests use this to connect to a stand-in
        self._problem: SourceError | None = None
        self._saved = float("-inf")

    @property
    def has_account(self) -> bool:
        return bool(self.keys.gcn_client_id and self.keys.gcn_client_secret)

    def health(self) -> Health:
        health = super().health()
        if self.enabled and not self.has_account:
            return replace(health, status="off", last_error=NO_ACCOUNT, next_check=None)
        return health

    def is_late(self) -> bool:
        if not self.enabled or not self.has_account:
            return False
        last = self.health().last_success
        return last is None or clock.now() - last > timedelta(minutes=10)

    def fetch(self, request: str) -> Any:
        raise SourceError("alerts arrive by themselves and cannot be asked for")

    def parse(self, raw: tuple[str, bytes]) -> Notice | None:
        return read_notice(*raw)

    # ---- listening

    def run(self, stop: threading.Event) -> None:
        """Listen until told to stop, waiting longer after each failure to connect."""
        if not self.enabled or not self.topics:
            return
        if not self.has_account:
            log.info("%s: %s", self.name, NO_ACCOUNT)
            return
        while not stop.is_set():
            health = self.health()
            if health.status == "blocked":
                return
            wait = 0.0
            if health.status == "error" and health.next_check:
                wait = (health.next_check - clock.now()).total_seconds()
            if stop.wait(max(wait, 0)):
                return
            try:
                self._listen(stop)
            except SourceError as exc:
                self._failed(exc)
            except Exception as exc:
                log.exception("%s: unexpected failure", self.name)
                self._failed(SourceError(f"unexpected failure ({type(exc).__name__})"))

    def _on_error(self, error: Any) -> None:
        """Called by the client. Only a failure to get a key needs anything from us."""
        text = str(error.str())
        if TOO_OFTEN.search(text):
            self._problem = SourceError(
                "NASA says this connects too often", retry_after=timedelta(minutes=30)
            )
        elif REFUSED.search(text):
            self._problem = SourceError(
                "NASA refused the GCN key in .env. It may be mistyped or expired", blocked=True
            )
        elif error.name() == "_AUTHENTICATION":
            self._problem = SourceError("NASA could not be reached to sign in")
        else:
            log.info("%s: %s", self.name, text)

    def _settings(self) -> dict[str, Any]:
        return {
            # The same name every time, so GCN sends what was missed while the engine was off.
            "group.id": self._group(),
            "enable.auto.commit": False,
            "error_cb": self._on_error,
            "logger": log,
            **self.options,
        }

    def _group(self) -> str:
        row = self.db.one("SELECT body FROM snapshots WHERE name = 'gcn:group'")
        if row:
            return str(row["body"])
        group = f"observatory-{uuid.uuid4()}"
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO snapshots VALUES ('gcn:group', ?, NULL, NULL, ?)",
                (clock.iso(clock.now()), group),
            )
        return group

    def _listen(self, stop: threading.Event) -> None:
        from confluent_kafka import OFFSET_END
        from gcn_kafka import Consumer

        def skip_old_heartbeats(consumer: Any, partitions: list[Any]) -> None:
            for partition in partitions:
                if partition.topic == HEARTBEAT:
                    partition.offset = OFFSET_END
            consumer.assign(partitions)

        if not self.keys.gcn_client_id or not self.keys.gcn_client_secret:
            raise SourceError(NO_ACCOUNT)
        self._problem = None
        consumer = Consumer(
            self._settings(),
            client_id=self.keys.gcn_client_id.get_secret_value(),
            client_secret=self.keys.gcn_client_secret.get_secret_value(),
        )
        try:
            consumer.subscribe([*self.topics, HEARTBEAT], on_assign=skip_old_heartbeats)
            heard = time.monotonic()
            silent = False
            while not stop.is_set():
                for message in consumer.consume(num_messages=10, timeout=1):
                    error, topic = message.error(), message.topic()
                    if error or topic is None:
                        # Usually "unknown topic", which means it had no alerts lately.
                        log.info("%s: %s", self.name, error.str() if error else "no topic")
                        continue
                    heard, silent = time.monotonic(), False
                    self._heard()
                    if topic != HEARTBEAT:
                        self._receive(topic, message.value() or b"")
                        consumer.commit(message=message, asynchronous=True)
                if self._problem:
                    raise self._problem
                if not silent and time.monotonic() - heard > SILENCE:
                    silent = True  # reported once. The client keeps trying by itself
                    self._failed(SourceError("NASA has been silent for 3 minutes"))
        finally:
            consumer.close()

    def _heard(self) -> None:
        if time.monotonic() - self._saved >= 60 or self.health().status != "ok":
            self._saved = time.monotonic()
            self._succeeded()

    def _receive(self, topic: str, value: bytes) -> None:
        """One bad message must never stop the ones after it."""
        if len(value) > MAX_BYTES:
            log.warning("%s: skipped a message of %d bytes", self.name, len(value))
            return
        try:
            notice = self.parse((topic, value))
            if notice:
                log.info("%s: %s %s", self.name, notice.kind, self.use(notice))
        except ValueError as exc:
            log.warning("%s: skipped a message from %s: %.200s", self.name, topic, exc)
        except Exception:
            log.exception("%s: could not use a message from %s", self.name, topic)
