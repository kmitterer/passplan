"""Keeps passplan-ui's Redis store current and tells the browsers what changed (design.md
§7.1, REQ-053).

At start-up the store is loaded from passplan-executive's API (:meth:`Updater.load`). The
event consumer's position is fixed before that, and its events wait until the load is done,
so nothing is missed. Then:

- a ``passplan.contact`` or ``passplan.task`` event makes the UI read that contact again
  from passplan-executive's API, which already holds the change (it publishes after it
  commits);
- command-control's ``task.begin`` and ``task.advance`` update step k of N directly;
- ``ground.contact-status`` signals give ground AOS and LOS;
- alerts go on the recent list; dynamic lists are read from their compacted topic;
- a schedule or a forecast makes the UI read the spacecraft's upcoming contacts and status
  again; a forecast replaces one that is cached (one is loaded only when a contact is
  opened, TC-42);
- an operator-action record (increment 6) makes the UI read its contact again, and the
  spacecraft's status for a pause, resume or DynamicListMode change, whichever browser or
  client sent the request.

Re-reads run beside the consumer and coalesce per contact, so a slow answer doesn't delay
the events behind it (TC-41: changes show within 1 s with several contacts active).

The operator's requests sent through passplan-ui apply their answers at once
(:meth:`Updater.apply_contact`, :meth:`Updater.apply_list`, :meth:`Updater.apply_statuses`).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
import random
from collections.abc import Awaitable, Callable
from typing import Any

from contracts import (
    AlertRaise,
    CloudEvent,
    ContactExecutionRef,
    ContactScheduleUpdate,
    ContactSignal,
    DynamicListUpdate,
    ForecastUpdate,
    OperatorActionRecord,
    TaskAdvance,
    TaskBegin,
    TaskComplete,
    TaskExecute,
    TaskExecution,
    events,
    format_time,
)
from pydantic import ValidationError
from redis.exceptions import RedisError
from service_kit import actions
from service_kit.kafka import INVALID_PAYLOAD
from simclock import Anchor, SimClock

from passplan_ui.executive import Executive, ExecutiveError, NotFoundError
from passplan_ui.failures import failure
from passplan_ui.hub import Hub
from passplan_ui.store import UiStore

log = logging.getLogger(__name__)

_ARRIVED: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "ui_event_arrived", default=None
)
"""When the event being applied reached Kafka (real epoch seconds), for its re-reads."""

CONTACT_EVENTS = (
    events.CONTACT_REJECT,
    events.CONTACT_START,
    events.CONTACT_STOP,
    events.CONTACT_HOLD,
    events.CONTACT_RESUME,
    events.CONTACT_COMPLETE,
    events.APPROVAL_REQUEST,
)
TASK_EVENTS = (events.TASK_CANCEL, events.TASK_PROMPT, events.TASK_STALL, events.TASK_RECOVER)
MODE_ACTIONS = ("passplan.pause", "passplan.resume", "dynamic-list-mode.set")
SPACECRAFT_LIST = "spacecraft-list"
"""The SSE name of the spacecraft index's rows."""
READS_AT_ONCE = 4
"""Re-reads from passplan-executive that run at once; the others wait their turn. Each holds
at most one Redis connection, so this bounds the connections they use (issue #40)."""
STATUSES = "statuses"
"""The re-read key of every spacecraft's status after a pause, resume or DynamicListMode
change: one ``GET /v1/spacecraft`` serves all the events that asked for it meanwhile."""
PACED_STATUSES = "statuses-paced"
"""The re-read key of every status after a schedule or forecast, which changes one
spacecraft's schedule version; only ``GET /v1/spacecraft`` lists it, so these re-reads start
at most every :data:`STATUSES_EVERY_S` and their cost doesn't grow with the event rate (#45)."""
STATUSES_EVERY_S = 0.5
"""Real seconds between the starts of two paced status re-reads (REQ-053 allows 1 s)."""
LAG_WARN_S = 1.0
"""An event applied more than this (real seconds) after it reached Kafka is logged as
``apply-lagging`` (#45)."""
LAG_LOG_EVERY_S = 10.0
"""At most one ``apply-lagging`` line per this many real seconds; it counts the others."""
LOAD_RETRY_S = 1.0
CLOCK_SETTLE_S = 0.05
"""Real seconds after a clock change takes effect before the pages are told."""


class Updater:
    """The consumers' handler and the start-up load. A component: ready once loaded."""

    name = "ui-updater"

    def __init__(
        self,
        store: UiStore,
        executive: Executive,
        hub: Hub,
        clock: SimClock,
        *,
        before_load: asyncio.Event | None = None,
    ) -> None:
        self.store = store
        self.executive = executive
        self.hub = hub
        self.clock = clock
        self.loaded = asyncio.Event()
        self.before_load = before_load
        self._task: asyncio.Task[None] | None = None
        self._jobs: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()
        self._reads = asyncio.Semaphore(READS_AT_ONCE)
        self.statuses_every_s = STATUSES_EVERY_S
        self._started: dict[str, float] = {}
        """When each paced re-read key last started (the event loop's time)."""
        self._asked: dict[str, float] = {}
        """The earliest arrival of the events waiting for each re-read key."""
        self._loaded_at = 0.0
        self._late = 0
        self._late_max = 0.0
        self._late_logged = -math.inf
        self._handlers: dict[str, Callable[[CloudEvent], Awaitable[None]]] = {
            events.TASK_EXECUTE: self._on_execute,
            events.TASK_COMPLETE: self._on_task_complete,
            events.TASK_BEGIN: self._on_progress,
            events.TASK_ADVANCE: self._on_progress,
            events.ALERT_RAISE: self._on_alert,
            events.SIGNAL_ACQUIRE: self._on_signal,
            events.SIGNAL_LOSE: self._on_signal,
            events.CONTACT_SCHEDULE_UPDATE: self._on_schedule,
            events.FORECAST_UPDATE: self._on_forecast,
            events.DYNAMIC_LIST_UPDATE: self._on_list,
            events.OPERATOR_ACTION_RECORD: self._on_operator_action,
        }
        for event_type in CONTACT_EVENTS:
            self._handlers[event_type] = self._on_contact
        for event_type in TASK_EVENTS:
            self._handlers[event_type] = self._on_task
        clock.on_anchor(self._on_anchor)

    # ------------------------------------------------------------------------ component

    async def start(self) -> None:
        self._task = asyncio.create_task(self._load_until_done(), name="ui-load")

    async def stop(self) -> None:
        for task in [self._task, *self._jobs.values()]:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def check(self) -> bool:
        return self.loaded.is_set()

    async def _load_until_done(self) -> None:
        if self.before_load is not None:
            await self.before_load.wait()
        while True:
            try:
                await self.load()
                return
            except (ExecutiveError, RedisError, OSError) as exc:
                log.warning(
                    "State not loaded; trying again",
                    extra={"event.action": actions.VIEW_NOT_LOADED, **failure(exc)},
                )
                await asyncio.sleep(LOAD_RETRY_S * (1 + random.random()))

    async def load(self) -> None:
        """Fill the store from passplan-executive's API."""
        fleet = await self.executive.spacecraft()
        await self.store.put_statuses(fleet)
        everything = await self.executive.contacts()
        by_scid: dict[str, list[dict[str, Any]]] = {view["scid"]: [] for view in fleet}
        for item in everything:
            by_scid.setdefault(item["scid"], []).append(item)
        for scid, items in by_scid.items():
            await self.store.put_upcoming(scid, items)
        active = {item["contact_id"] for item in everything if item["state"] == "active"}
        for contact_id in sorted(active | await self.store.active_ids()):
            await self.refresh_contact(contact_id, notify=False)
        self._loaded_at = self._real_now()
        self.loaded.set()
        log.info(
            "State loaded from passplan-executive",
            extra={
                "event.action": actions.STATE_LOADED,
                "details": {"spacecraft": len(fleet), "active": len(active)},
            },
        )
        self.hub.send("contacts-active", "upcoming", "header")

    # ------------------------------------------------------------------------ handlers

    async def handle(self, event: CloudEvent, record: Any) -> None:
        """Apply one event, then save the consumer's position (redis-keys.md §4)."""
        await self.loaded.wait()
        arrived = self._arrival(record)
        _ARRIVED.set(arrived)
        handler = self._handlers.get(event.type)
        if handler is not None:
            try:
                await handler(event)
            except ValidationError:
                # A malformed event from outside isn't passplan-ui's failure: skip it (#48).
                log.warning(
                    "Event rejected",
                    extra={
                        "event.action": actions.EVENT_REJECTED,
                        "event.reason": INVALID_PAYLOAD,
                        "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                    },
                )
            except ExecutiveError as exc:
                log.warning(
                    "Event not applied: passplan-executive didn't answer",
                    extra={
                        "event.action": actions.VIEW_NOT_LOADED,
                        **failure(exc),
                        "labels": {"cloudevent_type": event.type},
                    },
                )
        self._applied(arrived, event.type)
        if record is not None:
            await self.store.save_offset(record.topic, record.partition, record.offset)

    def _real_now(self) -> float:
        """Real time in epoch seconds (the clock's wall clock)."""
        return self.clock.wall.now().timestamp()

    def _arrival(self, record: Any) -> float:
        """When the event reached Kafka (its record's timestamp, real time), or now without
        one; never before the start-up load, which already read what came earlier."""
        now = self._real_now()
        stamp = getattr(record, "timestamp", None)
        if not isinstance(stamp, int | float) or stamp <= 0:
            return now
        return min(now, max(stamp / 1000, self._loaded_at))

    def _applied(self, arrived: float | None, what: str) -> None:
        """Log ``apply-lagging`` when an event, or a re-read it asked for, was applied more
        than :data:`LAG_WARN_S` after the event arrived (#45); one line per
        :data:`LAG_LOG_EVERY_S` at most, counting the late ones since the last."""
        if arrived is None:
            return
        lag = self._real_now() - arrived
        if lag <= LAG_WARN_S:
            return
        self._late += 1
        self._late_max = max(self._late_max, lag)
        now = self._real_now()
        if now - self._late_logged < LAG_LOG_EVERY_S:
            return
        log.warning(
            "Event applied late",
            extra={
                "event.action": actions.APPLY_LAGGING,
                "event.duration": int(self._late_max * 1e9),
                "details": {"applied": what, "late": self._late, "jobs": len(self._jobs)},
            },
        )
        self._late, self._late_max, self._late_logged = 0, 0.0, now

    # ------------------------------------------------------------------------ re-reads

    def _later(self, key: str, read: Callable[[], Awaitable[None]], *, every: float = 0.0) -> None:
        """Run a re-read from passplan-executive beside the consumer, so that one slow
        answer doesn't hold up the events behind it.

        Re-reads of the same thing coalesce: a key has at most one job, and the ones asked
        for while it waits or runs make it run once more (it reads the latest state), so at
        most one re-read per key is pending. At most :data:`READS_AT_ONCE` jobs read at once
        (issue #40); the others wait without holding a connection. A key with ``every``
        starts at most once per that many real seconds; it waits without a slot (#45)."""
        arrived = _ARRIVED.get()
        if arrived is not None:
            self._asked[key] = min(self._asked.get(key, arrived), arrived)
        if key in self._jobs:
            self._again.add(key)
            return

        async def run() -> None:
            try:
                loop = asyncio.get_running_loop()
                while True:
                    if every > 0:
                        wait = self._started.get(key, -math.inf) + every - loop.time()
                        if wait > 0:
                            await asyncio.sleep(wait)
                        self._started[key] = loop.time()
                    async with self._reads:
                        self._again.discard(key)
                        asked = self._asked.pop(key, None)
                        _ARRIVED.set(asked)
                        try:
                            await read()
                        except RedisError as exc:
                            log.warning(
                                "Event not applied: Redis error",
                                extra={"event.action": actions.VIEW_NOT_LOADED, **failure(exc)},
                            )
                        except (ExecutiveError, OSError) as exc:
                            log.warning(
                                "Event not applied: passplan-executive didn't answer",
                                extra={"event.action": actions.VIEW_NOT_LOADED, **failure(exc)},
                            )
                        self._applied(asked, key)
                    if key not in self._again:
                        return
            finally:
                self._jobs.pop(key, None)

        self._jobs[key] = asyncio.create_task(run(), name=f"ui-read-{key}")

    async def settle(self) -> None:
        """Wait until every re-read started so far is done (tests)."""
        while self._jobs:
            await asyncio.gather(*self._jobs.values(), return_exceptions=True)

    def _contact_later(self, contact_id: str) -> None:
        self._later(f"contact:{contact_id}", lambda: self.refresh_contact(contact_id))

    def _active_later(self, scid: str) -> None:
        self._later(f"active:{scid}", lambda: self.refresh_active(scid))

    async def refresh_contact(self, contact_id: str, *, notify: bool = True) -> None:
        """Read one contact again from passplan-executive and tell the pages."""
        try:
            detail = await self.executive.contact(contact_id)
        except NotFoundError:
            return  # deleted 7 days after it finished
        await self.apply_contact(detail, notify=notify)

    async def apply_contact(self, detail: dict[str, Any], *, notify: bool = True) -> None:
        """Store a contact as ``GET /v1/contacts/{id}`` returns it and tell the pages."""
        contact_id = detail["contact_id"]
        was_active, is_active = await self.store.put_contact(detail)
        if not notify:
            return
        names = [f"contact-{contact_id}", "header"]
        if was_active != is_active:
            names.append("contacts-active")
        if detail["state"] in ("scheduled", "rejected") or was_active != is_active:
            names.append("upcoming")
        self.hub.send(*names)

    async def refresh_active(self, scid: str) -> None:
        """Read every active contact of a spacecraft again (an event's contact is unknown)."""
        for item in await self.executive.contacts(view="active", scid=scid):
            await self.refresh_contact(item["contact_id"])

    async def refresh_spacecraft(self, scid: str) -> None:
        """Read the spacecraft's upcoming contacts and status again."""
        await self.store.put_upcoming(scid, await self.executive.contacts(scid=scid))
        self.hub.send("upcoming")
        self._later(PACED_STATUSES, self._refresh_statuses, every=self.statuses_every_s)

    async def apply_statuses(self, views: list[dict[str, Any]]) -> None:
        """Store spacecraft statuses as ``GET /v1/spacecraft`` lists them and tell the
        pages showing those that changed."""
        changed = await self.store.put_statuses(views)
        if changed:
            self.hub.send(*(f"spacecraft-{scid}" for scid in changed), SPACECRAFT_LIST)

    async def apply_list(self, update: dict[str, Any]) -> None:
        """Store a dynamic list (``passplan.dynamic-list.update``'s body) and tell the
        pages: the spacecraft's, and its active contacts' panels, which offer its activities.
        """
        scid = update["scid"]
        if not await self.store.put_list(scid, update):
            return
        names = [f"spacecraft-{scid}"]
        names += [
            f"contact-{c['contact_id']}" for c in await self.store.active() if c["scid"] == scid
        ]
        self.hub.send(*names)

    async def _on_contact(self, event: CloudEvent) -> None:
        self._contact_later(event.data_as(ContactExecutionRef).contact_id)

    async def _on_execute(self, event: CloudEvent) -> None:
        execute = event.data_as(TaskExecute)
        found = await self.store.contact_of_execution(execute.scid, execute.contact_execution_id)
        if found is None:
            self._active_later(execute.scid)
        else:
            self._contact_later(found)

    async def _on_task(self, event: CloudEvent) -> None:
        task = event.data_as(TaskExecution)
        found = await self.store.contact_of_task(task.task_id)
        if found is None:
            self._active_later(task.scid)
        else:
            self._contact_later(found)

    async def _on_task_complete(self, event: CloudEvent) -> None:
        complete = event.data_as(TaskComplete)
        self._contact_later(complete.contact_id)
        if complete.kind == "dynamic" and complete.result == "pass":
            # it may have uploaded a load (REQ-011, BD-107): the status shows it. Paced, as
            # dynamic tasks pass often (#45).
            self._later(PACED_STATUSES, self._refresh_statuses, every=self.statuses_every_s)

    async def _on_progress(self, event: CloudEvent) -> None:
        if event.type == events.TASK_BEGIN:
            begin = event.data_as(TaskBegin)
            scid, execution_id, step, count = begin.scid, begin.execution_id, None, begin.step_count
        else:
            advance = event.data_as(TaskAdvance)
            scid, execution_id = advance.scid, advance.execution_id
            step, count = advance.step, advance.step_count
        found = await self.store.progress(scid, execution_id, step, count)
        if found is None:
            # command-control was quicker than passplan.task.execute reached the UI
            await self.refresh_active(scid)
            found = await self.store.progress(scid, execution_id, step, count)
        if found is not None:
            self.hub.send(f"contact-{found}")

    async def _on_alert(self, event: CloudEvent) -> None:
        alert = event.data_as(AlertRaise)
        await self.store.add_alert({**alert.to_wire(), "raised_at": format_time(event.time)})
        self.hub.send("alerts", "header")
        if alert.code == "load-at-risk":
            # perhaps an uploaded load that isn't active (BD-107)
            self._later(PACED_STATUSES, self._refresh_statuses, every=self.statuses_every_s)

    async def _on_signal(self, event: CloudEvent) -> None:
        signal = event.data_as(ContactSignal)
        field = "ground_aos" if event.type == events.SIGNAL_ACQUIRE else "ground_los"
        if await self.store.ground_signal(signal.contact_id, field, signal.time):
            self.hub.send(f"contact-{signal.contact_id}")

    async def _on_schedule(self, event: CloudEvent) -> None:
        scid = event.data_as(ContactScheduleUpdate).scid
        self._later(f"spacecraft:{scid}", lambda: self.refresh_spacecraft(scid))

    async def _on_forecast(self, event: CloudEvent) -> None:
        """passplan-executive sends a forecast after it applied a schedule, so the upcoming
        list is read again here too (the schedule may reach the UI first). Only an opened
        (cached) forecast is replaced."""
        update = event.data_as(ForecastUpdate)
        scid = update.scid
        self._later(f"spacecraft:{scid}", lambda: self.refresh_spacecraft(scid))
        if await self.store.put_forecast(update.scid, update.to_wire(), only_cached=True):
            self.hub.send(f"forecast-{update.scid}")

    async def _on_list(self, event: CloudEvent) -> None:
        await self.apply_list(event.data_as(DynamicListUpdate).to_wire())

    async def _on_operator_action(self, event: CloudEvent) -> None:
        record = event.data_as(OperatorActionRecord)
        if record.contact_id:
            self._contact_later(record.contact_id)
        if record.action in MODE_ACTIONS:
            self._later(STATUSES, self._refresh_statuses)

    async def _refresh_statuses(self) -> None:
        await self.apply_statuses(await self.executive.spacecraft())

    # ------------------------------------------------------------------------ the clock

    def _on_anchor(self, anchor: Anchor) -> None:
        """Pages read the clock again once a change takes effect (250 ms after it is made,
        design.md §3)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = (anchor.wall_anchor - self.clock.wall.now()).total_seconds()
        loop.call_later(max(delay, 0.0) + CLOCK_SETTLE_S, self.hub.send, "clock")
