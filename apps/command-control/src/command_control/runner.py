"""The procedure runner: task executions from ``task.execute`` to ``task.finish``
(design.md §6.3, §6.6; model: ``TaskExecutionStates``).

A component: ready once the executions a previous process left incomplete are finished as
``interrupted by restart``. Task events are handled in order; each execution then runs as
its own asyncio task, any number at once. Every change of an execution is saved in Redis;
``task.finish`` is published once, by whichever ending comes first.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Final, Protocol

import redis.asyncio as aioredis
from contracts import (
    CloudEvent,
    CommandAck,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    Telecommand,
    TelemetryValue,
    events,
)
from contracts.fields import format_time
from contracts.payload import Payload
from pydantic import ValidationError
from service_kit import actions
from service_kit.backoff import retrying
from service_kit.redis_keys import CommandControl
from simclock import SimClock

from command_control import metrics
from command_control.execution import (
    FRAME_GRACE_REAL_S,
    FRAME_GRACE_SIM_S,
    FRAME_STREAM_IDLE_REAL_S,
    Context,
    Execution,
    StepFailed,
    TooManyStepsError,
)
from command_control.faults import FaultRegistry, Phase, ProcedureFault
from command_control.procedures import (
    Fetcher,
    ProcedureUnknownError,
    Script,
    ScriptInvalidError,
    ScriptUnavailableError,
    load_script,
)
from command_control.states import Guards, Machine, Status, Trigger
from command_control.store import ExecutionStore

log = logging.getLogger(__name__)

SERVICE: Final = "command-control"
CANCEL_WAIT_S = 2.0
"""How long (real) a cancel waits for the script to unwind."""
MESSAGE_LENGTH = 500
INTERRUPTED = "interrupted by restart"


def restarted(state: str | None) -> str:
    """``ExecutorRestart`` on a saved record that isn't complete (``state`` as
    ``GET /v1/executions/{id}`` gives it): ``interruptedRequested`` or
    ``interruptedRunning`` (BD-104)."""
    status = {"requested": Status.REQUESTED, "prompting": Status.PROMPTING}.get(
        state or "", Status.EXECUTING
    )
    return Machine(status=status).fire(Trigger.EXECUTOR_RESTART)


class Publisher(Protocol):
    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...


@dataclass(eq=False)
class AckWaiter:
    ack: CommandAck | None = None
    event: asyncio.Event = field(default_factory=asyncio.Event)


class Runner:
    """Every execution of this process."""

    name = "runner"

    def __init__(
        self,
        clock: SimClock,
        publisher: Publisher,
        redis: aioredis.Redis,
        fetcher: Fetcher,
        *,
        loads_dir: Path,
        ready_to_publish: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self.clock = clock
        self.loads_dir = loads_dir
        self._publisher = publisher
        self._redis = redis
        self._store = ExecutionStore(redis)
        self._fetch = fetcher
        self._ready_to_publish = ready_to_publish
        self.executions: dict[str, Execution] = {}
        """Executions not yet finished."""
        self._by_scid: dict[str, set[Execution]] = {}
        self._acks: dict[str, AckWaiter] = {}
        self.frame_grace_real_s = FRAME_GRACE_REAL_S
        self._latest_frame: dict[str, datetime] = {}
        self._frame_arrived: dict[str, datetime] = {}
        """When (real) the last frame for each SCID arrived."""
        self._horizons: dict[str, list[tuple[datetime, asyncio.Future[None]]]] = {}
        self._background: set[asyncio.Task[Any]] = set()
        self._saving: dict[str, asyncio.Task[None]] = {}
        """Background saves in flight, by execution ID."""
        self._dirty: set[str] = set()
        self._task: asyncio.Task[None] | None = None
        self.faults = FaultRegistry()
        self.stopping = False
        self.ready = asyncio.Event()

    # ------------------------------------------------------------------ component

    async def start(self) -> None:
        self._task = asyncio.create_task(self._start(), name="runner")

    async def stop(self) -> None:
        """Stop without finishing: the records stay active, and the next start finishes them
        as ``interrupted by restart``."""
        self.stopping = True
        tasks = [t for t in (self._task, *self._background) if t is not None]
        for ex in self.executions.values():
            tasks.extend(ex.timers)
            if ex.task is not None:
                tasks.append(ex.task)
        for task in tasks:
            task.cancel()
        if tasks:
            # A script that ignores cancellation is left behind, not waited for.
            await asyncio.wait(tasks, timeout=CANCEL_WAIT_S)

    async def check(self) -> bool:
        return self.ready.is_set()

    async def _start(self) -> None:
        await self.clock.wait_known()
        if self._ready_to_publish is not None:
            await self._ready_to_publish()
        await retrying("redis", self.reconcile)
        self.ready.set()

    async def reconcile(self) -> None:
        """Finish what a previous process left incomplete (design.md §6.3, Restart).

        A record already complete wasn't published yet: its ``task.finish`` is published
        as recorded. Any other is finished as ``fail``, ``interrupted by restart``.
        """
        for execution_id in await self._store.active():
            record = await self._store.load(execution_id)
            if record is None:
                await self._store.published(execution_id)
                continue
            interrupted = record.get("state") != "complete"
            interruption = restarted(record.get("state")) if interrupted else None
            if interrupted:
                record |= {
                    "state": "complete",
                    "result": "fail",
                    "failed_step": None,
                    "message": INTERRUPTED,
                    "prompt": None,
                    "finished_at": format_time(self.clock.now()),
                }
                await self._store.save(execution_id, record)
            finish = TaskFinish(
                scid=record["scid"],
                task_id=record["task_id"],
                execution_id=execution_id,
                result=record["result"],
                step=record.get("step") or 0,
                failed_step=record.get("failed_step"),
                message=record["message"],
            )
            await retrying(
                "kafka",
                partial(
                    self._send,
                    events.TASK_FINISH,
                    record["scid"],
                    finish,
                    record.get("traceparent"),
                ),
            )
            await self._store.published(execution_id)
            metrics.EXECUTIONS.labels(record["result"]).inc()
            labels = {
                "scid": record["scid"],
                "task_id": record["task_id"],
                "execution_id": execution_id,
            }
            if interrupted:
                log.warning(
                    "Execution interrupted by restart",
                    extra={
                        "event.action": actions.EXECUTION_INTERRUPTED,
                        "event.outcome": "failure",
                        "event.reason": "interrupted",
                        "labels": labels,
                        "details": {"transition": interruption},
                    },
                )
            else:
                log.log(
                    logging.INFO if record["result"] == "pass" else logging.WARNING,
                    "Execution finish published after restart",
                    extra={
                        "event.action": actions.EXECUTION_FINISHED,
                        "event.reason": "published-after-restart",
                        "labels": labels,
                        "details": {"result": record["result"]},
                    },
                )

    # ------------------------------------------------------------------ task events

    async def handle_task_event(self, event: CloudEvent, record: Any) -> None:
        """A ``passplan.task.v1`` record; other task events on the topic are not ours."""
        await self.ready.wait()
        if event.type == events.TASK_EXECUTE:
            execute = self._read(event, TaskExecute)
            if execute is not None:
                await self.execute(execute, event.traceparent)
        elif event.type == events.TASK_CANCEL:
            cancel = self._read(event, TaskCancel)
            if cancel is not None:
                await self.cancel(cancel)
        await retrying("redis", partial(self._save_offset, record))

    async def _save_offset(self, record: Any) -> None:
        key = CommandControl.offset(record.topic, record.partition)
        await self._redis.set(key, str(record.offset))

    async def execute(self, request: TaskExecute, traceparent: str | None) -> None:
        execution_id = request.execution_id
        if execution_id in self.executions or await retrying(
            "redis", partial(self._store.exists, execution_id)
        ):
            log.info(
                "Duplicate task.execute ignored",
                extra={
                    "event.action": actions.EXECUTION_DUPLICATE,
                    "labels": {
                        "scid": request.scid,
                        "task_id": request.task_id,
                        "execution_id": execution_id,
                    },
                },
            )
            return
        ex = Execution(
            execution_id=execution_id,
            task_id=request.task_id,
            scid=request.scid,
            requested_at=self.clock.now(),
            procedure_id=request.procedure_id,
            arguments=dict(request.arguments),
            traceparent=traceparent,
            faults=self.faults.bind(request.scid, request.procedure_id),
        )
        self.executions[execution_id] = ex
        self._by_scid.setdefault(ex.scid, set()).add(ex)
        metrics.EXECUTIONS_RUNNING.inc()
        await retrying("redis", partial(self._save, ex))
        log.info(
            "Execution requested",
            extra={
                "event.action": actions.EXECUTION_REQUESTED,
                "labels": ex.labels()
                | {"activity_id": request.activity_id}
                | {"contact_execution_id": request.contact_execution_id},
                "details": {"kind": request.kind},
            },
        )
        for fault_id, kind in ex.faults.ids:
            log.info(
                "Fault applied",
                extra={
                    "event.action": actions.FAULT_APPLIED,
                    "labels": ex.labels(),
                    "details": {"kind": kind, "fault_id": fault_id},
                },
            )
        ex.task = asyncio.create_task(self._run(ex), name=f"execution-{execution_id}")

    async def cancel(self, request: TaskCancel) -> None:
        execution_id = request.execution_id
        ex = self.executions.get(execution_id)
        if ex is None:
            if await retrying("redis", partial(self._store.exists, execution_id)):
                self._cancel_after_finish(request)
                return
            # Unknown: record it, so a later task.execute with this ID is ignored (§6.6).
            # The machine starts in requested and takes cancelledEarly (BD-104, D-37).
            ex = Execution(
                execution_id=execution_id,
                task_id=request.task_id,
                scid=request.scid,
                requested_at=self.clock.now(),
                cancel_reason=request.reason,
            )
            ex.machine.fire(Trigger.TASK_CANCEL)  # cancelledEarly
            await self._finish(ex, "cancelled", "cancelled before execute", "cancelled")
            return
        if ex.finished:
            self._cancel_after_finish(request)
            return
        if ex.cancel_reason is not None:
            return  # already being cancelled
        if ex.faults.ignore_cancel:
            # The script carries on to its natural end and publishes its real task.finish
            # then (design.md §6.7, build log D-22).
            log.info(
                "Cancel ignored by a fault",
                extra={
                    "event.action": actions.CANCEL_IGNORED,
                    "event.reason": "ignore-cancel",
                    "labels": ex.labels(),
                },
            )
            return
        self._apply_cancel(ex, request.reason)

    def _apply_cancel(self, ex: Execution, reason: str) -> None:
        ex.cancel_reason = reason
        if ex.task is not None:
            ex.task.cancel()
        self._spawn(self._complete_cancel(ex))

    def _cancel_after_finish(self, request: TaskCancel) -> None:
        log.info(
            "Cancel after finish ignored",
            extra={
                "event.action": actions.CANCEL_AFTER_FINISH,
                "labels": {
                    "scid": request.scid,
                    "task_id": request.task_id,
                    "execution_id": request.execution_id,
                },
            },
        )

    async def _complete_cancel(self, ex: Execution) -> None:
        if ex.task is not None:
            await asyncio.wait({ex.task}, timeout=CANCEL_WAIT_S)  # real time
        if ex.finished:
            return
        ex.machine.fire(Trigger.TASK_CANCEL)  # cancelledEarly or cancelledRunning
        await self._finish(ex, "cancelled", f"cancelled: {ex.cancel_reason}", "cancelled")

    # ------------------------------------------------------------------ one execution

    async def _run(self, ex: Execution) -> None:
        assert ex.procedure_id is not None
        try:
            source = await self._fetch(ex.procedure_id)
            script = load_script(source, ex.procedure_id)
        except ProcedureUnknownError:
            await self._unavailable(ex, "procedure unknown", "procedure-unknown")
            return
        except ScriptUnavailableError:
            await self._unavailable(ex, "script unavailable", "script-unavailable")
            return
        except ScriptInvalidError:
            await self._unavailable(ex, "script invalid", "script-invalid")
            return
        await self._stall(ex, "begin")  # a cancel meanwhile stops it here: no task.begin
        if ex.cancel_reason is not None or ex.finished:
            return
        ex.machine.fire(Trigger.SCRIPT_LOAD)  # loaded
        ex.step_count = script.steps
        await self.publish(
            ex,
            events.TASK_BEGIN,
            TaskBegin(
                scid=ex.scid,
                task_id=ex.task_id,
                execution_id=ex.execution_id,
                step_count=script.steps,
            ),
        )
        await self._save(ex)
        log.info(
            "Execution begun",
            extra={
                "event.action": actions.EXECUTION_BEGUN,
                "labels": ex.labels(),
                "details": {"step_count": script.steps},
            },
        )
        await self._script(ex, script)

    async def _unavailable(self, ex: Execution, message: str, code: str) -> None:
        if ex.finished or ex.cancel_reason is not None:
            return
        ex.machine.fire(Trigger.SCRIPT_FAIL)  # unavailable
        await self._finish(ex, "fail", message, code)

    async def _script(self, ex: Execution, script: Script) -> None:
        steps = script.steps
        try:
            await script.run(Context(ex, self), dict(ex.arguments or {}))
        except TooManyStepsError:
            await self._failed(ex, Trigger.STEP_OVERRUN, "more steps than STEPS", "too-many-steps")
        except StepFailed as exc:
            await self._failed(
                ex, Trigger.STEP_FAIL, exc.message, "step-failed", failed_step=exc.step
            )
        except asyncio.CancelledError:
            if ex.cancel_reason is not None or ex.finished or self.stopping:
                raise
            await self._failed(
                ex, Trigger.SCRIPT_ERROR, "script error: CancelledError", "script-error"
            )
        except BaseException as exc:  # SystemExit, KeyboardInterrupt and the like (§6.6)
            # Caught here, inside the execution's task: if it left the task, asyncio would
            # re-raise SystemExit or KeyboardInterrupt in the event loop and stop the service.
            await self._failed(
                ex, Trigger.SCRIPT_ERROR, f"script error: {type(exc).__name__}", "script-error"
            )
        else:
            if ex.faults.overrun_s is not None:
                await self.clock.sleep(ex.faults.overrun_s)  # cancellable
            if ex.verified_step == steps:
                if not ex.finished and ex.cancel_reason is None:
                    self._recovered(ex)
                    ex.machine.fire(Trigger.STEP_VERIFY, Guards(last_step=True))
                    await self._finish(ex, "pass", f"completed {steps} steps", "completed")
            else:
                await self._failed(
                    ex,
                    Trigger.RUN_END,
                    f"ended after step {ex.started_steps} of {steps}",
                    "ended-early",
                )

    @staticmethod
    def _recovered(ex: Execution) -> None:
        """A failed step the script caught and went on from is ``recover`` (BD-104)."""
        if ex.failed_step is not None:
            ex.machine.fire(Trigger.STEP_FAIL, Guards(recoverable=True))  # recover
            ex.failed_step = None

    async def _failed(
        self,
        ex: Execution,
        trigger: Trigger,
        message: str,
        code: str,
        *,
        failed_step: int | None = None,
    ) -> None:
        """The run ended in ``fail``: ``failed`` (an uncaught ``StepFailed``), ``endedEarly``,
        ``tooManySteps`` or ``scriptError``. Whatever the script caught before is
        ``recover``; a trigger the state refuses (none is expected) ends as ``failed``."""
        if ex.finished or ex.cancel_reason is not None:
            return
        if trigger is not Trigger.STEP_FAIL:
            self._recovered(ex)
        if not ex.machine.can_fire(trigger):
            trigger = Trigger.STEP_FAIL
        ex.machine.fire(trigger)
        await self._finish(ex, "fail", message, code, failed_step=failed_step)

    async def _finish(
        self,
        ex: Execution,
        result: str,
        message: str,
        code: str,
        *,
        failed_step: int | None = None,
    ) -> None:
        """Finish once: save the record as complete, publish ``task.finish``, then forget the
        execution. Until it is published the record stays in the active set, so a restart
        publishes it then (at least once)."""
        if ex.finished:
            return
        ex.finished = True
        ex.result = result
        ex.message = message[:MESSAGE_LENGTH]
        ex.finish_failed_step = failed_step
        ex.finished_at = self.clock.now()
        await self._stall(ex, "finish")
        await self._saved(ex)
        await retrying("redis", partial(self._save, ex))
        finish = TaskFinish(
            scid=ex.scid,
            task_id=ex.task_id,
            execution_id=ex.execution_id,
            result=result,
            step=ex.verified_step,
            failed_step=failed_step,
            message=ex.message,
        )
        await self.publish(ex, events.TASK_FINISH, finish)
        await retrying("redis", partial(self._store.published, ex.execution_id))
        self._forget(ex)
        metrics.EXECUTIONS.labels(result).inc()
        log.log(
            logging.INFO if result == "pass" else logging.WARNING,
            "Execution finished",
            extra={
                "event.action": actions.EXECUTION_FINISHED,
                "event.outcome": "success" if result == "pass" else "failure",
                "event.reason": code,
                "labels": ex.labels(),
                "details": {
                    "result": result,
                    "step": ex.verified_step,
                    "failed_step": failed_step,
                },
            },
        )

    def _forget(self, ex: Execution) -> None:
        for timer in ex.timers:
            timer.cancel()
        if self.executions.pop(ex.execution_id, None) is not None:
            metrics.EXECUTIONS_RUNNING.dec()
        listeners = self._by_scid.get(ex.scid)
        if listeners is not None:
            listeners.discard(ex)

    # ------------------------------------------------------------------ faults (§6.7)

    def inject(self, fault: ProcedureFault) -> str:
        """Keep ``fault`` for the next executions of its procedure; its ID."""
        return self.faults.add(fault)

    def clear_faults(self) -> int:
        """Drop the pending faults (not yet bound to an execution); how many."""
        return self.faults.clear()

    async def _stall(self, ex: Execution, phase: Phase) -> None:
        seconds = ex.faults.stall(phase)
        if seconds is not None:
            await self.clock.sleep(seconds)

    # ------------------------------------------------------------------ called by ctx

    async def step_verified(self, ex: Execution, step: int) -> None:
        assert ex.step_count is not None
        await self._stall(ex, "advance")
        ex.verified_step = step
        if step < ex.step_count:
            ex.machine.fire(Trigger.STEP_VERIFY)  # nextStep
        await self.publish(
            ex,
            events.TASK_ADVANCE,
            TaskAdvance(
                scid=ex.scid,
                task_id=ex.task_id,
                execution_id=ex.execution_id,
                step=step,
                step_count=ex.step_count,
            ),
        )
        await self._save(ex)
        log.debug(
            "Step verified",
            extra={
                "event.action": actions.STEP_VERIFIED,
                "labels": ex.labels(),
                "details": {"step": step},
            },
        )

    async def prompt(self, ex: Execution, text: str) -> None:
        failed_step = ex.failed_step
        if failed_step is not None:
            ex.machine.fire(Trigger.STEP_FAIL, Guards(prompt_defined=True))  # prompt
        else:
            ex.machine.fire(Trigger.SCRIPT_PROMPT)  # promptWithoutFailure
        ex.failed_step = None
        prompt_id = str(uuid.uuid4())
        ex.prompt = {"prompt_id": prompt_id, "text": text}
        await self.publish(
            ex,
            events.TASK_PROMPT_REQUEST,
            TaskPrompt(
                scid=ex.scid,
                task_id=ex.task_id,
                execution_id=ex.execution_id,
                prompt_id=prompt_id,
                failed_step=failed_step,
                text=text,
            ),
        )
        await self._save(ex)
        log.info(
            "Execution prompted",
            extra={
                "event.action": actions.EXECUTION_PROMPTED,
                "labels": ex.labels() | {"prompt_id": prompt_id},
                "details": {"failed_step": failed_step},
            },
        )

    def ground_command(self, ex: Execution, value: str, delay_s: float) -> None:
        """The ground-equipment mock: accepts at once, sets ``value`` true later."""
        metrics.COMMANDS.labels("ground").inc()

        async def later() -> None:
            await self.clock.sleep(delay_s)
            ex.set_ground(value)

        ex.timers.append(asyncio.create_task(later()))

    async def uplink(
        self, ex: Execution, command: str, params: dict[str, Any], timeout_s: float
    ) -> CommandAck | None:
        """Uplink a telecommand; its acknowledgement, or ``None`` if none came in time."""
        telecommand = Telecommand(
            scid=ex.scid,
            command_id=str(uuid.uuid4()),
            command=command,
            params=params,
            execution_id=ex.execution_id,
        )
        waiter = AckWaiter()
        self._acks[telecommand.command_id] = waiter
        try:
            deadline = self.clock.now() + timedelta(seconds=timeout_s)
            await self.publish(ex, events.TELECOMMAND_SEND, telecommand)
            await self.clock.wait_event(waiter.event, deadline)
            if waiter.ack is None:
                await self.frames_until(ex.scid, deadline, waiter.event)
        finally:
            self._acks.pop(telecommand.command_id, None)
        ack = waiter.ack
        result = "not-verified" if ack is None else ack.result
        metrics.COMMANDS.labels(result).inc()
        return ack

    def save_soon(self, ex: Execution) -> None:
        """Save in the background (``ctx.log`` isn't async); one save at a time, repeated
        while there are changes it didn't include."""
        self._dirty.add(ex.execution_id)
        if ex.execution_id in self._saving:
            return

        async def save() -> None:
            try:
                await asyncio.sleep(0)
                while ex.execution_id in self._dirty and not ex.finished:
                    self._dirty.discard(ex.execution_id)
                    await retrying("redis", partial(self._save, ex))
            finally:
                self._dirty.discard(ex.execution_id)
                self._saving.pop(ex.execution_id, None)

        task = asyncio.create_task(save())
        self._saving[ex.execution_id] = task
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _saved(self, ex: Execution) -> None:
        """Wait for a background save in flight, so it can't land after the final one."""
        task = self._saving.get(ex.execution_id)
        if task is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(task)

    # ------------------------------------------------------------------ telemetry

    def on_frame(
        self,
        scid: str,
        sampled_at: datetime,
        values: dict[str, TelemetryValue],
        acks: list[CommandAck],
    ) -> None:
        """A frame from ground: values for the steps waiting, acknowledgements for sends."""
        self._frame_arrived[scid] = self.clock.wall.now()
        latest = self._latest_frame.get(scid)
        if latest is None or sampled_at > latest:
            self._latest_frame[scid] = sampled_at
        for ex in list(self._by_scid.get(scid, ())):
            ex.on_frame(sampled_at, values)
        for ack in acks:
            waiter = self._acks.get(ack.command_id)
            if waiter is not None and waiter.ack is None:
                waiter.ack = ack
                waiter.event.set()
        horizons = self._horizons.get(scid)
        if horizons:
            for moment, future in horizons:
                if sampled_at >= moment and not future.done():
                    future.set_result(None)

    def frames_reached(self, scid: str, moment: datetime) -> bool:
        """A frame sampled at or after ``moment`` has arrived for ``scid``."""
        latest = self._latest_frame.get(scid)
        return latest is not None and latest >= moment

    def frame_grace_s(self, scid: str) -> float:
        """How long (real) to wait at a deadline for frames still on their way for ``scid``:
        none if its frames aren't flowing, otherwise at most :data:`FRAME_GRACE_REAL_S`
        real and :data:`FRAME_GRACE_SIM_S` simulated (D-45)."""
        arrived = self._frame_arrived.get(scid)
        if arrived is None or self.frame_grace_real_s <= 0:
            return 0.0
        if (self.clock.wall.now() - arrived).total_seconds() > FRAME_STREAM_IDLE_REAL_S:
            return 0.0
        anchor = self.clock.anchor
        speed = anchor.speed if anchor is not None else 1.0
        return min(self.frame_grace_real_s, FRAME_GRACE_SIM_S / speed)

    async def frames_until(
        self,
        scid: str,
        moment: datetime,
        also: asyncio.Event | None = None,
        timeout_real_s: float | None = None,
    ) -> None:
        """Wait until a frame sampled at or after ``moment`` has arrived for ``scid`` (the
        frames sampled before it are then in), ``also`` is set, or ``timeout_real_s`` (real)
        has passed (by default :meth:`frame_grace_s`)."""
        if timeout_real_s is None:
            timeout_real_s = self.frame_grace_s(scid)
        if timeout_real_s <= 0 or self.frames_reached(scid, moment):
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (moment, future)
        self._horizons.setdefault(scid, []).append(entry)
        waits: set[asyncio.Future[Any]] = {future}
        other = asyncio.ensure_future(also.wait()) if also is not None else None
        if other is not None:
            waits.add(other)
        try:
            await asyncio.wait(waits, timeout=timeout_real_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if other is not None:
                other.cancel()
            horizons = self._horizons.get(scid, [])
            if entry in horizons:
                horizons.remove(entry)
            if not horizons:
                self._horizons.pop(scid, None)

    # ------------------------------------------------------------------ reads

    async def record(self, execution_id: str) -> dict[str, Any] | None:
        ex = self.executions.get(execution_id)
        if ex is not None:
            return ex.view()
        return await self._store.load(execution_id)

    # ------------------------------------------------------------------ I/O

    async def publish(self, ex: Execution, event_type: str, payload: Payload) -> None:
        await retrying("kafka", partial(self._send, event_type, ex.scid, payload, ex.traceparent))

    async def _send(
        self, event_type: str, scid: str, payload: Payload, traceparent: str | None
    ) -> None:
        event = CloudEvent.build(
            type=event_type,
            source=SERVICE,
            time=self.clock.now(),
            subject=scid,
            data=payload,
            traceparent=traceparent,
        )
        await self._publisher.publish(events.EVENT_TOPICS[event_type], scid, event)

    async def _save(self, ex: Execution) -> None:
        await self._store.save(ex.execution_id, ex.view() | {"traceparent": ex.traceparent})

    def _read[P: Payload](self, event: CloudEvent, model: type[P]) -> P | None:
        try:
            return event.data_as(model)
        except ValidationError:
            log.warning(
                "Event rejected",
                extra={
                    "event.action": actions.EVENT_REJECTED,
                    "event.reason": "invalid-payload",
                    "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                },
            )
            return None

    def _spawn(self, coroutine: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
