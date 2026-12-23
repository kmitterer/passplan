"""passplan-executive's runtime (design.md §4.1): the state of every spacecraft in memory,
written to PostgreSQL with its events in one transaction (§4.6), one runner per spacecraft
that evaluates its contacts when something is due, and the consumers that feed it.

Every change to one spacecraft holds that spacecraft's lock: a consumed event, a catalog
change, or the runner's evaluation. If the transaction fails, the spacecraft is reloaded
from PostgreSQL, so memory never keeps a change that wasn't saved.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from functools import partial
from typing import Any

from contracts import (
    CloudEvent,
    ContactScheduleUpdate,
    DynamicListUpdate,
    Payload,
    ProcedureRetire,
    ProcedureUpdate,
    SpacecraftStateReport,
    TaskAdvance,
    TaskBegin,
    TaskFinish,
    TaskPrompt,
    TemplateRetire,
    TemplateUpdate,
    events,
)
from pydantic import ValidationError
from service_kit import actions
from service_kit.outbox import OutboxRelay, first_delivery
from service_kit.postgres import Database
from simclock import SimClock
from sqlalchemy.exc import DBAPIError, IntegrityError

from passplan_executive import cache, engine, operator_requests, reconcile, store
from passplan_executive.domain import Catalog, Procedure, Spacecraft, Telemetry, Template
from passplan_executive.engine import Ctx, Effects

log = logging.getLogger(__name__)

RETRY_FIRST_S = 0.2
RETRY_MAX_S = 5.0
RUNNER_ERROR_PAUSE_S = 1.0

Change = Callable[[Ctx], None]


def _new_id() -> str:
    return str(uuid.uuid4())


class Executive:
    """The component that owns passplan-executive's state."""

    name = "executive"

    def __init__(
        self,
        database: Database,
        relay: OutboxRelay,
        clock: SimClock,
        *,
        redis: Any = None,
        lookup: reconcile.Lookup | None = None,
    ) -> None:
        self._database = database
        self._relay = relay
        self._clock = clock
        self._redis = redis
        self._lookup = lookup
        self.catalog = Catalog()
        self.fleet: dict[str, Spacecraft] = {}
        self.loaded = asyncio.Event()
        """State read from PostgreSQL; the catalog consumer may apply changes."""
        self.catalog_read = asyncio.Event()
        """Set once the catalog topics are read: ``main`` puts the catalog consumer's
        ``caught_up`` here."""
        self.ready = asyncio.Event()
        self._saved: set[str] = set()
        """SCIDs with a ``spacecraft`` row."""
        self._locks: dict[str, asyncio.Lock] = {}
        self._wakes: dict[str, asyncio.Event] = {}
        self._runners: dict[str, asyncio.Task[None]] = {}
        self._task: asyncio.Task[None] | None = None
        self.forecast_hook: Callable[[str], None] | None = None
        """Called with the SCID after a committed change that affects its forecast."""

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self._task = asyncio.create_task(self._prepare(), name="executive")

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._runners.values()) if t is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def check(self) -> bool:
        return self.ready.is_set()

    async def _prepare(self) -> None:
        await self._database.migrated.wait()
        await self._clock.wait_known()
        while True:
            try:
                async with self._database.engine.connect() as connection:
                    self.fleet = await store.load(connection)
                break
            except (DBAPIError, OSError):
                await asyncio.sleep(RETRY_MAX_S)
        self._saved = set(self.fleet)
        self.loaded.set()
        await self.catalog_read.wait()
        log.info(
            "State loaded",
            extra={
                "event.action": actions.STATE_LOADED,
                "details": {
                    "spacecraft": len(self.fleet),
                    "contacts": sum(len(sc.contacts) for sc in self.fleet.values()),
                    "procedures": len(self.catalog.procedures),
                    "templates": len(self.catalog.templates),
                },
            },
        )
        for scid in sorted(self.fleet):
            if self._lookup is not None:
                views = await reconcile.fetch(self.fleet[scid], self._lookup)
                if views:
                    await self.change(scid, partial(reconcile.apply, views=views))
            await self.change(scid, _rebuild_stale_templates)
            if self._redis is not None:
                await cache.write_all(self._redis, self.fleet[scid])
        self.ready.set()
        for scid in sorted(self.fleet):
            self._ensure_runner(scid)

    # ------------------------------------------------------------ changes

    def _spacecraft(self, scid: str) -> Spacecraft:
        """The spacecraft; any valid SCID starts in the automated modes."""
        found = self.fleet.get(scid)
        if found is None:
            found = self.fleet[scid] = Spacecraft(scid)
        return found

    async def change(
        self,
        scid: str,
        fn: Change,
        *,
        inbound: tuple[CloudEvent, str] | None = None,
        from_runner: bool = False,
    ) -> bool:
        """Apply ``fn`` to one spacecraft and save what it did with its events, in one
        transaction (with ``inbound``'s inbox row). False if ``inbound`` was a repeat."""
        delay = RETRY_FIRST_S
        async with self._locks.setdefault(scid, asyncio.Lock()):
            while True:
                sc = self._spacecraft(scid)
                try:
                    applied, fx = await self._apply(sc, fn, inbound)
                    break
                except (operator_requests.Refused, operator_requests.NotFound):
                    raise  # checked before anything changed
                except IntegrityError:
                    await self._reload(scid)
                    raise
                except (DBAPIError, OSError):
                    log.warning(
                        "State not saved; trying again",
                        extra={
                            "event.action": actions.STATE_NOT_SAVED,
                            "event.outcome": "failure",
                            "labels": {"scid": scid},
                        },
                    )
                    await self._reload(scid)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, RETRY_MAX_S)
                except Exception:
                    await self._reload(scid)
                    raise
        if fx is not None and not fx.empty:
            self._relay.wake()
            if self._redis is not None:
                await cache.write(self._redis, self.fleet[scid], fx)
        if fx is not None and fx.forecast and self.forecast_hook is not None:
            self.forecast_hook(scid)
        if not from_runner and self.ready.is_set():
            self._ensure_runner(scid)
            self.wake(scid)
        return applied

    async def operate[T](self, scid: str, fn: Callable[[Ctx], T]) -> T:
        """Apply an operator request to one spacecraft (design.md §4.9) and return what
        ``fn`` returned. :class:`~passplan_executive.operator_requests.Refused` and
        ``NotFound`` come through unchanged: nothing was changed."""
        results: list[T] = []
        await self.change(scid, lambda ctx: results.append(fn(ctx)))
        return results[0]

    async def _apply(
        self,
        sc: Spacecraft,
        fn: Change,
        inbound: tuple[CloudEvent, str] | None,
    ) -> tuple[bool, Effects | None]:
        ctx = Ctx(sc, self.catalog, self._clock.now(), _new_id)
        if sc.scid not in self._saved:
            ctx.fx.spacecraft = True  # its first change saves its row
        if inbound is None:
            fn(ctx)
            if not ctx.fx.empty:
                async with self._database.engine.begin() as connection:
                    await store.save(connection, sc, ctx.fx, ctx.now)
                self._saved.add(sc.scid)
            return True, ctx.fx
        event, topic = inbound
        async with self._database.engine.begin() as connection:
            if not await first_delivery(connection, event, topic):
                _duplicate(event, topic)
                return False, None
            fn(ctx)
            await store.save(connection, sc, ctx.fx, ctx.now)
        self._saved.add(sc.scid)
        return True, ctx.fx

    async def _reload(self, scid: str) -> None:
        """Memory may hold a change that wasn't saved: read the spacecraft again."""
        try:
            async with self._database.engine.connect() as connection:
                fleet = await store.load(connection, scid=scid)
        except (DBAPIError, OSError):
            return  # tried again with the next attempt
        loaded = fleet.get(scid, Spacecraft(scid))
        previous = self.fleet.get(scid)
        if previous is not None:
            loaded.telemetry = previous.telemetry
        self.fleet[scid] = loaded

    # ------------------------------------------------------------ runners

    def wake(self, scid: str) -> None:
        self._wakes.setdefault(scid, asyncio.Event()).set()

    def _ensure_runner(self, scid: str) -> None:
        runner = self._runners.get(scid)
        if runner is None or runner.done():
            self._runners[scid] = asyncio.create_task(self._run(scid), name=f"runner-{scid}")

    async def _run(self, scid: str) -> None:
        """Evaluate the spacecraft's contacts now, then when the next thing is due or
        something changed. Timers follow the clock: a speed change or a pause re-arms them."""
        wake = self._wakes.setdefault(scid, asyncio.Event())
        while True:
            wake.clear()
            try:
                await self.change(scid, engine.evaluate, from_runner=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Evaluation failed", extra={"labels": {"scid": scid}})
                await asyncio.sleep(RUNNER_ERROR_PAUSE_S)
                continue
            sc = self.fleet.get(scid)
            due = engine.next_due(sc, self._clock.now()) if sc is not None else None
            await self._clock.wait_event(wake, until=due)

    # ------------------------------------------------------------ consumed events

    async def on_main(self, event: CloudEvent, record: Any) -> None:
        """Schedules, dynamic lists and command-control's task events (consumer group)."""
        await self.ready.wait()
        handler = _MAIN_HANDLERS.get(event.type)
        if handler is None:
            return
        model, apply = handler
        payload = _read(event, model, record.topic)
        if payload is None:
            return
        scid: str = payload.scid  # type: ignore[attr-defined]
        await self.change(
            scid, partial(_apply_then_evaluate, apply, payload), inbound=(event, record.topic)
        )

    async def on_catalog(self, event: CloudEvent, record: Any) -> None:
        """Procedures and templates: compacted topics read from the beginning at each start,
        kept in memory (the topics are the copy)."""
        await self.loaded.wait()
        try:
            procedure_id, contact_type = self._catalog_change(event)
        except ValidationError:
            _rejected(event, record.topic)
            return
        if (procedure_id is None and contact_type is None) or not self.ready.is_set():
            return  # while starting, contacts are checked once the catalog is read
        for scid in sorted(self.fleet):
            await self.change(
                scid,
                lambda ctx: engine.apply_catalog(
                    ctx, contact_type=contact_type, procedure_id=procedure_id
                ),
            )

    def _catalog_change(self, event: CloudEvent) -> tuple[str | None, str | None]:
        """Apply one catalog event; the procedure or contact type that changed.

        The latest event of a key wins, whatever its version: passplan-administrator is the
        only producer and a key's events stay in order, so a file put back to an older
        version (a revert) is followed too (D-31)."""
        if event.type in (events.PROCEDURE_UPDATE, events.PROCEDURE_RETIRE):
            return self._procedure_change(event), None
        if event.type in (events.TEMPLATE_UPDATE, events.TEMPLATE_RETIRE):
            return None, self._template_change(event)
        return None, None

    def _procedure_change(self, event: CloudEvent) -> str | None:
        catalog = self.catalog
        if event.type == events.PROCEDURE_UPDATE:
            update = event.data_as(ProcedureUpdate)
            catalog.procedures[update.procedure_id] = Procedure.from_update(update)
            return update.procedure_id
        retire = event.data_as(ProcedureRetire)
        known = catalog.procedures.get(retire.procedure_id)
        if known is None:
            return None
        known.retired = True
        return retire.procedure_id

    def _template_change(self, event: CloudEvent) -> str | None:
        catalog = self.catalog
        if event.type == events.TEMPLATE_UPDATE:
            document = event.data_as(TemplateUpdate)
            catalog.templates[document.contact_type] = Template(
                document.contact_type, document.version, document
            )
            return document.contact_type
        retire = event.data_as(TemplateRetire)
        template = catalog.templates.get(retire.contact_type)
        if template is None:
            return None
        template.retired = True
        return retire.contact_type

    async def on_state(self, event: CloudEvent, record: Any) -> None:
        """``spacecraft-state.report``: the latest telemetry, for constraints (REQ-021), and
        for the uploaded load's check (REQ-011, BD-107): a report that shows it isn't active
        raises ``load-at-risk`` at once."""
        if event.type != events.SPACECRAFT_STATE_REPORT:
            return
        report = _read(event, SpacecraftStateReport, record.topic)
        if report is None:
            return
        values: dict[str, Any] = dict(report.values)
        values.update(
            tx_state=report.tx_state,
            battery_soc=report.battery_soc,
            storage_used_pct=report.storage_used_pct,
            schedule_version=report.schedule_version,
        )
        await self.loaded.wait()
        sc = self._spacecraft(report.scid)
        telemetry = Telemetry(sampled_at=report.sampled_at, values=values)
        sc.telemetry = telemetry
        if self._redis is not None:
            await cache.write_state(
                self._redis, report.scid, telemetry, (record.topic, record.partition, record.offset)
            )
        load = sc.uploaded_load
        if (
            self.ready.is_set()
            and load is not None
            and not load.not_active_alerted
            and load.not_active(telemetry) is not None
        ):
            await self.change(report.scid, engine.load_not_active)
        elif self.ready.is_set() and any(c.phase == "active" for c in sc.contacts.values()):
            self.wake(report.scid)


def _apply_then_evaluate(apply: Callable[[Ctx, Any], None], payload: Any, ctx: Ctx) -> None:
    """Apply an inbound event and evaluate at once, in the same transaction, so that what it
    allows (the next task after a task.complete) is published with it (TC-11). An evaluation
    error doesn't lose the event: it is logged and the runner evaluates again."""
    apply(ctx, payload)
    try:
        engine.evaluate(ctx)
    except Exception:
        log.exception("Evaluation failed", extra={"labels": {"scid": ctx.sc.scid}})


def _rebuild_stale_templates(ctx: Ctx) -> None:
    """Contacts built from a template version that changed while passplan-executive was
    down are rebuilt (REQ-007)."""
    stale = {
        c.contact_type
        for c in ctx.sc.contacts.values()
        if c.phase == "scheduled"
        and (template := ctx.catalog.template(c.contact_type)) is not None
        and template.version != c.template_version
    }
    for contact_type in sorted(stale):
        engine.apply_catalog(ctx, contact_type=contact_type)


def _read[P: Payload](event: CloudEvent, model: type[P], topic: str) -> P | None:
    """The event's payload, or ``None`` if it doesn't validate (logged; design.md §2.4)."""
    try:
        return event.data_as(model)
    except ValidationError:
        _rejected(event, topic)
        return None


def _rejected(event: CloudEvent, topic: str) -> None:
    """A CloudEvent whose payload doesn't validate is skipped: ``event-rejected``, warn
    (logging.md §3), e.g. a schedule with an old-form contact ID (REQ-065)."""
    log.warning(
        "Event rejected",
        extra={
            "event.action": actions.EVENT_REJECTED,
            "event.reason": "invalid-payload",
            "labels": {"topic": topic, "cloudevent_id": event.id, "cloudevent_type": event.type},
        },
    )


def _duplicate(event: CloudEvent, topic: str) -> None:
    log.info(
        "Event already handled",
        extra={
            "event.action": actions.EVENT_DUPLICATE,
            "labels": {"topic": topic, "cloudevent_id": event.id, "cloudevent_type": event.type},
        },
    )


_MAIN_HANDLERS: dict[str, tuple[type[Payload], Callable[[Ctx, Any], None]]] = {
    events.CONTACT_SCHEDULE_UPDATE: (ContactScheduleUpdate, engine.apply_schedule),
    events.DYNAMIC_LIST_UPDATE: (DynamicListUpdate, engine.apply_dynamic_list),
    events.TASK_BEGIN: (TaskBegin, engine.on_begin),
    events.TASK_ADVANCE: (TaskAdvance, engine.on_advance),
    events.TASK_PROMPT_REQUEST: (TaskPrompt, engine.on_prompt),
    events.TASK_FINISH: (TaskFinish, engine.on_finish),
}
