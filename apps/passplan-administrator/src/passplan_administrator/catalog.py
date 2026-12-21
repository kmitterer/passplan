"""The published catalog of procedures and templates (design.md §5.1, REQ-101).

Every 2 s (real) the content folder is scanned. Each difference from what was last
published (table ``catalog_item``) is published through the outbox in its own transaction:

- a new, changed or reappearing item: ``procedure.update`` or ``template.update``;
- an item that disappeared or became invalid: ``procedure.retire`` or ``template.retire``
  with the last published version and revision, then a tombstone for its key.

Because ``catalog_item`` survives restarts, a restart publishes only the differences.
The API serves the valid items of the last scan whose changes were all published.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from contracts import (
    CloudEvent,
    ProcedureRetire,
    ProcedureUpdate,
    TemplateRetire,
    TemplateUpdate,
    events,
    topics,
)
from contracts.payload import Payload
from service_kit import actions
from service_kit.backoff import backoff_delays
from service_kit.outbox import OutboxRelay, stage, stage_event
from service_kit.postgres import Database
from simclock import SimClock
from sqlalchemy import text

from passplan_administrator.content import (
    Kind,
    LoadedProcedure,
    LoadedTemplate,
    Rejection,
    Scan,
    scan_content,
)
from passplan_administrator.metrics import CATALOG_CHANGES, CONTENT_REJECTED

log = logging.getLogger(__name__)

SERVICE = "passplan-administrator"
SCAN_INTERVAL_S = 2.0


@dataclass(frozen=True, slots=True)
class Published:
    """A row of ``catalog_item``."""

    version: int
    revision: str
    retired: bool


@dataclass(frozen=True, slots=True)
class Change:
    """One difference to publish."""

    kind: Kind
    key: str
    retire: bool
    version: int
    revision: str
    payload: Payload


def differences(scan: Scan, published: dict[tuple[Kind, str], Published]) -> list[Change]:
    """What to publish so that the catalog matches ``scan``, in a stable order.

    Updates come first (procedures, then templates) and retirements last (templates, then
    procedures), so a template never names a procedure retired earlier in the same scan.
    """
    changes: list[Change] = []
    current: dict[Kind, dict[str, ProcedureUpdate | TemplateUpdate]] = {
        "procedure": {key: item.payload for key, item in scan.procedures.items()},
        "template": {key: item.payload for key, item in scan.templates.items()},
    }
    for kind in ("procedure", "template"):
        for key, payload in sorted(current[kind].items()):
            before = published.get((kind, key))
            if before is None or before.retired or before.revision != payload.revision:
                changes.append(Change(kind, key, False, payload.version, payload.revision, payload))
    for kind in ("template", "procedure"):
        for (published_kind, key), before in sorted(published.items()):
            if published_kind != kind or before.retired or key in current[kind]:
                continue
            retire: Payload
            if kind == "procedure":
                retire = ProcedureRetire(
                    procedure_id=key, version=before.version, revision=before.revision
                )
            else:
                retire = TemplateRetire(
                    contact_type=key, version=before.version, revision=before.revision
                )
            changes.append(Change(kind, key, True, before.version, before.revision, retire))
    return changes


_EVENT_TYPES: dict[tuple[Kind, bool], str] = {
    ("procedure", False): events.PROCEDURE_UPDATE,
    ("procedure", True): events.PROCEDURE_RETIRE,
    ("template", False): events.TEMPLATE_UPDATE,
    ("template", True): events.TEMPLATE_RETIRE,
}
_TOPICS: dict[Kind, str] = {"procedure": topics.PROCEDURE.name, "template": topics.TEMPLATE.name}
_ACTIONS: dict[tuple[Kind, bool], str] = {
    ("procedure", False): actions.PROCEDURE_UPDATED,
    ("procedure", True): actions.PROCEDURE_RETIRED,
    ("template", False): actions.TEMPLATE_UPDATED,
    ("template", True): actions.TEMPLATE_RETIRED,
}


class Catalog:
    """Keeps the published catalog in step with the content folder. A component."""

    name = "catalog"

    def __init__(
        self,
        content_dir: Path,
        database: Database,
        clock: SimClock,
        relay: OutboxRelay,
        *,
        interval_s: float = SCAN_INTERVAL_S,
    ) -> None:
        self._content_dir = content_dir
        self._database = database
        self._clock = clock
        self._relay = relay
        self._interval_s = interval_s
        self._published: dict[tuple[Kind, str], Published] | None = None
        self._logged_rejections: dict[tuple[Kind, str], str] = {}
        self._task: asyncio.Task[None] | None = None
        self.procedures: dict[str, LoadedProcedure] = {}
        self.templates: dict[str, LoadedTemplate] = {}
        self.synced = asyncio.Event()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="catalog")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def check(self) -> bool:
        return self.synced.is_set()

    async def _run(self) -> None:
        await self._database.migrated.wait()
        await self._clock.wait_known()
        delays = backoff_delays()
        while True:
            try:
                await self.sync_once()
                delays = backoff_delays()
                delay = self._interval_s
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "Catalog not published, retrying",
                    extra={
                        "event.action": actions.CATALOG_SYNC,
                        "event.outcome": "failure",
                        "details": {"error": type(exc).__name__},
                    },
                )
                self._published = None  # read the table again: a change may have committed
                delay = max(self._interval_s, next(delays))
            await asyncio.sleep(delay)

    async def sync_once(self) -> list[Change]:
        """Scan the content folder and publish the differences."""
        scan = await asyncio.to_thread(scan_content, self._content_dir)
        self._log_rejections(scan.rejections)
        if self._published is None:
            self._published = await self._load_published()
        changes = differences(scan, self._published)
        for change in changes:
            await self._publish(change)
        self.procedures = scan.procedures
        self.templates = scan.templates
        self.synced.set()
        return changes

    async def _load_published(self) -> dict[tuple[Kind, str], Published]:
        async with self._database.engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT kind, key, version, revision, retired FROM catalog_item")
            )
            return {
                (row.kind, row.key): Published(row.version, row.revision, row.retired)
                for row in rows
            }

    async def _publish(self, change: Change) -> None:
        assert self._published is not None
        now = self._clock.now()
        topic = _TOPICS[change.kind]
        event = CloudEvent.build(
            type=_EVENT_TYPES[(change.kind, change.retire)],
            source=SERVICE,
            time=now,
            data=change.payload,
        )
        async with self._database.engine.begin() as connection:
            await stage_event(connection, topic, change.key, event)
            if change.retire:
                await stage(connection, topic, change.key, None, event_id=str(uuid.uuid4()))
            await connection.execute(
                text(
                    "INSERT INTO catalog_item (kind, key, version, revision, retired, "
                    "published_at) VALUES (:kind, :key, :version, :revision, :retired, :now) "
                    "ON CONFLICT (kind, key) DO UPDATE SET version = EXCLUDED.version, "
                    "revision = EXCLUDED.revision, retired = EXCLUDED.retired, "
                    "published_at = EXCLUDED.published_at"
                ),
                {
                    "kind": change.kind,
                    "key": change.key,
                    "version": change.version,
                    "revision": change.revision,
                    "retired": change.retire,
                    "now": now,
                },
            )
        self._published[(change.kind, change.key)] = Published(
            change.version, change.revision, change.retire
        )
        self._relay.wake()
        CATALOG_CHANGES.labels(change.kind, "retire" if change.retire else "update").inc()
        labels = {"procedure_id": change.key} if change.kind == "procedure" else {}
        log.info(
            "Catalog item retired" if change.retire else "Catalog item published",
            extra={
                "event.action": _ACTIONS[(change.kind, change.retire)],
                "event.outcome": "success",
                "labels": labels,
                "details": {
                    "kind": change.kind,
                    "key": change.key,
                    "version": change.version,
                    "revision": change.revision,
                },
            },
        )

    def _log_rejections(self, rejections: list[Rejection]) -> None:
        """Log each rejected content once, until it changes or becomes valid."""
        current: dict[tuple[Kind, str], str] = {}
        for rejection in rejections:
            item = (rejection.kind, rejection.key)
            current[item] = rejection.fingerprint
            if self._logged_rejections.get(item) == rejection.fingerprint:
                continue
            CONTENT_REJECTED.labels(rejection.kind).inc()
            log.warning(
                "Content rejected",
                extra={
                    "event.action": actions.CONTENT_REJECTED,
                    "event.outcome": "failure",
                    "event.reason": rejection.reason,
                    "details": {
                        "kind": rejection.kind,
                        "key": rejection.key,
                        "path": rejection.path,
                        "problem": rejection.detail,
                    },
                },
            )
        self._logged_rejections = current
