"""Runs the daily cycle on simulated time (design.md §6.1, BD-36, REQ-703, REQ-705).

The steps come from :func:`mission_planning.planning.cycle`. Each waits for its simulated
time, then for every spacecraft: writes the load file, publishes the schedule and adds the
``spc-load`` (or the step's extra activity). Each part is recorded in Redis after it was
published, and skipped when the record shows it was done, so a restart neither repeats
what was already published nor misses what wasn't (at least once; passplan-administrator
adds each activity ID once).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Protocol

from contracts import ActivityAdd, CloudEvent, LoadFile, events
from contracts.fields import format_time
from contracts.payload import Payload
from service_kit import actions
from service_kit.backoff import retry_with_backoff
from simclock import SimClock

from mission_planning import planning
from mission_planning.planning import ActivityStep, Plan, ScheduleStep, Step
from mission_planning.scenario import Scenario, Visibility, load_scenario
from mission_planning.state import PlanningState

log = logging.getLogger(__name__)

SERVICE = "mission-planning"


async def _retrying[T](name: str, operation: Callable[[], Awaitable[T]]) -> T:
    """Run ``operation``; only after a failure retry it with backoff (and log)."""
    try:
        return await operation()
    except asyncio.CancelledError:
        raise
    except Exception:
        return await retry_with_backoff(name, operation)


class Publisher(Protocol):
    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...


class Planner:
    """The daily cycle. A component: ready once the scenario is loaded."""

    name = "planner"

    def __init__(
        self,
        clock: SimClock,
        publisher: Publisher,
        state: PlanningState,
        *,
        content_dir: Path,
        scenario_name: str,
        loads_dir: Path,
        ready_to_publish: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self._clock = clock
        self._publisher = publisher
        self._state = state
        self._content_dir = content_dir
        self._scenario_name = scenario_name
        self._loads_dir = loads_dir
        self._ready_to_publish = ready_to_publish
        self._task: asyncio.Task[None] | None = None
        self.scenario: Scenario | None = None
        self.plan: Plan | None = None
        self.steps_done = 0

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="planner")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def check(self) -> bool:
        return self.plan is not None

    def load(self) -> Plan:
        scenario, visibilities = load_scenario(self._content_dir, self._scenario_name)
        return self.use(scenario, visibilities)

    def use(self, scenario: Scenario, visibilities: list[Visibility]) -> Plan:
        self.scenario = scenario
        self.plan = planning.plan(scenario, visibilities)
        log.info(
            "Scenario loaded",
            extra={
                "event.action": actions.SCENARIO_LOADED,
                "event.outcome": "success",
                "details": {
                    "scenario": scenario.scenario,
                    "spacecraft": len(scenario.spacecraft),
                    "visibilities": len(visibilities),
                    "contacts": len(self.plan.contacts),
                    "steps": len(self.plan.steps),
                },
            },
        )
        return self.plan

    async def _run(self) -> None:
        try:
            plan = self.plan or await asyncio.to_thread(self.load)
        except ValueError:
            log.exception(
                "Scenario not loaded",
                extra={"event.action": actions.SCENARIO_LOADED, "event.outcome": "failure"},
            )
            return
        await self._clock.wait_known()
        if self._ready_to_publish is not None:
            await self._ready_to_publish()
        for step in plan.steps:

            async def done(step: Step = step) -> bool:
                return await self._done(step)

            if await _retrying("redis", done):
                self.steps_done += 1
                continue
            await self._clock.sleep_until(step.at)
            await self.run_step(step)
            self.steps_done += 1

    async def run_step(self, step: Step) -> None:
        """Do every part of ``step`` not yet recorded as done."""
        assert self.scenario is not None
        if isinstance(step, ScheduleStep):
            for scid in self.scenario.scids:

                async def one(scid: str = scid) -> None:
                    await self._schedule(step, scid)

                await _retrying("publish", one)
        else:
            await _retrying("publish", lambda: self._activity(step))
        log.info(
            "Cycle step completed",
            extra={
                "event.action": actions.CYCLE_STEP_COMPLETED,
                "event.outcome": "success",
                "details": {"kind": step.kind, "at": format_time(step.at)},
            },
        )

    async def _done(self, step: Step) -> bool:
        assert self.scenario is not None
        if isinstance(step, ActivityStep):
            return await self._state.issued(step.activity.scid, step.activity.activity_id)
        for scid in self.scenario.scids:
            if await self._state.schedule_version(scid) < step.version:
                return False
            if step.load_day is not None and not await self._state.issued(
                scid, planning.spc_load_id(scid, step.load_day)
            ):
                return False
        return True

    async def _schedule(self, step: ScheduleStep, scid: str) -> None:
        assert self.plan is not None
        contacts = self.plan.contacts
        if step.load_day is not None:
            await asyncio.to_thread(
                self._write_load, planning.load_file(contacts, scid, step.load_day, step.version)
            )
        if await self._state.schedule_version(scid) < step.version:
            update = planning.snapshot(contacts, scid, step.horizon, step.version)
            await self._publish(events.CONTACT_SCHEDULE_UPDATE, scid, update)
            await self._state.record_schedule(update)
            log.info(
                "Schedule published",
                extra={
                    "event.action": actions.SCHEDULE_PUBLISHED,
                    "labels": {"scid": scid},
                    "details": {
                        "schedule_version": step.version,
                        "contacts": len(update.contacts),
                    },
                },
            )
        if step.load_day is not None:
            add = planning.spc_load(
                scid, step.load_day, step.version, self._loadfile(scid, step.load_day).as_posix()
            )
            await self._add(add)

    async def _activity(self, step: ActivityStep) -> None:
        await self._add(step.activity)

    async def _add(self, add: ActivityAdd) -> None:
        if await self._state.issued(add.scid, add.activity_id):
            return
        await self._publish(events.ACTIVITY_ADD, add.scid, add)
        await self._state.record_issued(add.scid, add.activity_id)
        log.info(
            "Activity issued",
            extra={
                "event.action": actions.ACTIVITY_ISSUED,
                "labels": {"scid": add.scid, "activity_id": add.activity_id},
                "details": {"procedure": add.procedure_id},
            },
        )

    async def _publish(self, event_type: str, scid: str, payload: Payload) -> None:
        event = CloudEvent.build(
            type=event_type,
            source=SERVICE,
            time=self._clock.now(),
            subject=scid,
            data=payload,
        )
        await self._publisher.publish(events.EVENT_TOPICS[event_type], scid, event)

    def _loadfile(self, scid: str, day: date) -> Path:
        return self._loads_dir / scid / f"{day.isoformat()}.json"

    def _write_load(self, load: LoadFile) -> None:
        """Write atomically: a reader never sees half a file."""
        path = self._loadfile(load.scid, load.load_date)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(json.dumps(load.to_wire(), indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        log.info(
            "Load file written",
            extra={
                "event.action": actions.LOAD_FILE_WRITTEN,
                "labels": {"scid": load.scid},
                "details": {
                    "load_date": load.load_date.isoformat(),
                    "schedule_version": load.schedule_version,
                    "contacts": len(load.contacts),
                },
            },
        )
