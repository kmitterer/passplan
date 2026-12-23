"""One task execution and the procedure API ``ctx`` (design.md §6.3, §6.6).

Each ``await ctx.send(...)`` and ``await ctx.wait_for(...)`` is one step, numbered from 1
in the order they start. A verified step publishes ``task.advance``; a failed one raises
:class:`StepFailed` in the script. All times are simulated: a paused clock pauses every
timeout.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from contracts import LoadFile, TelemetryValue
from contracts.constraints import Constraint, holds, parse_constraint
from contracts.fields import format_time
from contracts.rf import COMMAND_PATTERN
from pydantic import ValidationError
from service_kit import actions

from command_control.faults import Bound, FailStepFault
from command_control.states import Guards, Machine, Status, Trigger

if TYPE_CHECKING:
    from command_control.runner import Runner

log = logging.getLogger(__name__)

ACK_TIMEOUT_S = 30.0
LOG_ENTRIES = 50
LOG_LENGTH = 200
PROMPT_LENGTH = 500
MAX_FRAMES_SINCE_SEND = 100
"""Frames kept between a send and the next wait_for (one every 2 s while transmitting)."""
GROUND_COMMANDS: dict[str, tuple[str, float]] = {
    "GEP_CHECK": ("gep_ready", 5.0),
    "ARCHIVE_TELEMETRY": ("archive_done", 10.0),
}
"""Ground commands: the ground value each sets true, and after how many seconds."""
COMMAND_RE = re.compile(COMMAND_PATTERN)

INVALID_COMMAND = "invalid command"
INVALID_PARAMS = "invalid params"
INVALID_CONDITION = "invalid condition"
LOAD_FILE_INVALID = "load file invalid"


class StepFailed(Exception):
    """A step failed. ``step`` is its number, ``message`` why."""

    def __init__(self, step: int, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


class TooManyStepsError(BaseException):
    """A step past ``STEPS`` started. A ``BaseException``, so ``except Exception`` in a
    script doesn't catch it."""


FRAME_GRACE_REAL_S = 0.3
"""At a step's deadline, the most (real) to wait for frames sampled before it that are still
on their way (spacecraft -> ground -> command-control). The hops take real time, which at 30x
is 30 times as much simulated time: without this a deadline would race them and a result
could depend on the speed (TC-51, TC-62). It ends as soon as a frame sampled at or after the
deadline arrives. It is capped at :data:`FRAME_GRACE_SIM_S` simulated, and skipped when the
SCID's frames aren't flowing (:data:`FRAME_STREAM_IDLE_REAL_S`): with no link, the
transmitter off or a SCID without telemetry nothing is in transit, and a timeout must end on
time (D-45, #52)."""

FRAME_GRACE_SIM_S = 1.5
"""The frame grace is at most this much simulated time at the current speed, so a timeout
ends at most 1.5 s simulated late at any speed (0.15 s real at 10x; D-45)."""

FRAME_STREAM_IDLE_REAL_S = 1.0
"""A SCID's frames are flowing if one arrived within this much real time; otherwise (or if
none ever did) there is no frame grace (D-45)."""


@dataclass(eq=False)
class Waiter:
    """A ``wait_for`` step waiting for frames or ground values."""

    began: datetime
    until: datetime | None = None
    """Set at the deadline: frames sampled later don't count."""
    frames: list[dict[str, TelemetryValue]] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)


def _ground_values() -> dict[str, bool]:
    return {name: False for name, _ in GROUND_COMMANDS.values()}


@dataclass(eq=False)
class Execution:
    """One attempt to execute a task."""

    execution_id: str
    task_id: str
    scid: str
    requested_at: datetime
    procedure_id: str | None = None
    arguments: dict[str, Any] | None = None
    traceparent: str | None = None
    machine: Machine = field(default_factory=Machine)
    step_count: int | None = None
    started_steps: int = 0
    verified_step: int = 0
    failed_step: int | None = None
    """The latest step, while it failed and the script hasn't gone on yet."""
    result: str | None = None
    message: str | None = None
    finish_failed_step: int | None = None
    finished_at: datetime | None = None
    prompt: dict[str, str] | None = None
    log: list[dict[str, str]] = field(default_factory=list)
    cancel_reason: str | None = None
    finished: bool = False
    task: asyncio.Task[None] | None = None
    ground: dict[str, bool] = field(default_factory=_ground_values)
    waiters: set[Waiter] = field(default_factory=set)
    timers: list[asyncio.Task[None]] = field(default_factory=list)
    faults: Bound = field(default_factory=Bound)
    """Faults on demand bound to this execution (design.md §6.7)."""
    sent_at: datetime | None = None
    """When the latest ``send`` step began: a later ``wait_for`` accepts frames sampled from
    then on (design.md §6.3, issue #24)."""
    since_send: list[dict[str, TelemetryValue]] = field(default_factory=list)
    """Frames sampled at or after ``sent_at``, received before a ``wait_for`` began."""

    @property
    def status(self) -> Status:
        return self.machine.status

    def on_frame(self, sampled_at: datetime, values: dict[str, TelemetryValue]) -> None:
        """A frame for this execution's spacecraft: kept if sampled since the latest send
        began, and offered to the steps that wait."""
        if self.sent_at is not None and sampled_at >= self.sent_at:
            self.since_send.append(values)
            del self.since_send[:-MAX_FRAMES_SINCE_SEND]
        for waiter in self.waiters:
            if sampled_at >= waiter.began and (waiter.until is None or sampled_at <= waiter.until):
                waiter.frames.append(values)
                waiter.changed.set()

    def begin_send(self, now: datetime) -> None:
        """A ``send`` step begins: the window of the next ``wait_for`` starts now."""
        self.sent_at = now
        self.since_send = []

    def set_ground(self, name: str) -> None:
        self.ground[name] = True
        for waiter in self.waiters:
            waiter.changed.set()

    def view(self) -> dict[str, Any]:
        """``GET /v1/executions/{id}``, ``None`` where a field has no value."""
        return {
            "execution_id": self.execution_id,
            "task_id": self.task_id,
            "scid": self.scid,
            "procedure_id": self.procedure_id,
            "arguments": self.arguments,
            "state": self.status.api_state,
            "step": self.verified_step if self.step_count is not None else None,
            "step_count": self.step_count,
            "result": self.result,
            "failed_step": self.finish_failed_step,
            "message": self.message,
            "prompt": self.prompt if self.status is Status.PROMPTING else None,
            "log": list(self.log) or None,
            "requested_at": format_time(self.requested_at),
            "finished_at": None if self.finished_at is None else format_time(self.finished_at),
        }

    def labels(self) -> dict[str, str]:
        labels = {"scid": self.scid, "task_id": self.task_id, "execution_id": self.execution_id}
        if self.procedure_id is not None:
            labels["procedure_id"] = self.procedure_id
        return labels


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


class Context:
    """The ``ctx`` a procedure's ``run(ctx, args)`` receives."""

    StepFailed = StepFailed

    def __init__(self, execution: Execution, runner: Runner) -> None:
        self._ex = execution
        self._runner = runner

    @property
    def scid(self) -> str:
        return self._ex.scid

    @property
    def task_id(self) -> str:
        return self._ex.task_id

    @property
    def execution_id(self) -> str:
        return self._ex.execution_id

    # ------------------------------------------------------------------ steps

    async def send(self, command: str, **params: Any) -> None:
        """One step: send a command; verified when accepted (a ground command at once)."""
        step = await self._begin_step()  # a fault may stall or fail the step first (§6.7)
        self._ex.begin_send(self._runner.clock.now())
        if not isinstance(command, str) or not COMMAND_RE.fullmatch(command):
            self._fail(step, INVALID_COMMAND)
        try:
            json.dumps(params, allow_nan=False)
        except (TypeError, ValueError):
            self._fail(step, INVALID_PARAMS)
        ground = GROUND_COMMANDS.get(command)
        if ground is not None:
            self._runner.ground_command(self._ex, *ground)
            await self._verified(step)
            return
        if command == "LOAD_SPC":
            params = await self._load_params(step, params)
        try:
            ack = await self._runner.uplink(self._ex, command, params, ACK_TIMEOUT_S)
        except ValidationError:
            self._fail(step, INVALID_PARAMS)
        self._alive()
        if ack is None:
            self._fail(step, f"command not verified within {ACK_TIMEOUT_S:g} s")
        if ack.result != "accepted":
            self._fail(step, f"command rejected: {ack.reason or 'no reason given'}")
        await self._verified(step)

    async def wait_for(self, condition: str, timeout_s: float) -> None:
        """One step: wait until ``condition`` holds on the execution's ground values or on
        frames sampled at or after the start of the execution's latest ``send`` step (or of
        this step if it has sent nothing), so that a value from before the command never
        verifies it and a frame it caused isn't missed when the ack is late (issue #24)."""
        step = await self._begin_step()
        clock = self._runner.clock
        began = clock.now()
        try:
            constraint = parse_constraint(condition)
        except (TypeError, ValueError, AttributeError):
            self._fail(step, INVALID_CONDITION)
        if not _is_number(timeout_s) or timeout_s <= 0:
            self._fail(step, INVALID_CONDITION)
        deadline = began + timedelta(seconds=timeout_s)
        if self._ex.sent_at is None:
            waiter = Waiter(began=began)
        else:
            waiter = Waiter(began=self._ex.sent_at, frames=list(self._ex.since_send))
        self._ex.waiters.add(waiter)
        runner = self._runner
        grace_end: float | None = None
        try:
            while True:
                self._alive()
                waiter.changed.clear()
                if self._holds(constraint, waiter):
                    break
                if clock.now() < deadline:
                    await clock.wait_event(waiter.changed, deadline)
                    continue
                # At the deadline: frames sampled before it may still be on their way.
                waiter.until = deadline
                loop = asyncio.get_running_loop()
                if grace_end is None:
                    grace_end = loop.time() + runner.frame_grace_s(self._ex.scid)
                left = grace_end - loop.time()
                if left <= 0 or runner.frames_reached(self._ex.scid, deadline):
                    self._fail(step, f"condition not met within {timeout_s:g} s")
                await runner.frames_until(self._ex.scid, deadline, waiter.changed, left)
        finally:
            self._ex.waiters.discard(waiter)
        await self._verified(step)

    def _holds(self, constraint: Constraint, waiter: Waiter) -> bool:
        if constraint.name in self._ex.ground:
            return holds(constraint, self._ex.ground[constraint.name])
        frames, waiter.frames = waiter.frames, []
        return any(holds(constraint, values.get(constraint.name)) for values in frames)

    # ------------------------------------------------------------------ not steps

    async def prompt(self, text: str) -> NoReturn:
        """Ask the operator. Never returns: every response cancels the execution (BD-56)."""
        self._alive()
        await self._runner.prompt(self._ex, str(text)[:PROMPT_LENGTH])
        await asyncio.Future()  # until task.cancel
        raise AssertionError("unreachable")  # pragma: no cover

    async def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` of simulated time; not a step."""
        self._alive()
        await self._runner.clock.sleep(seconds)
        self._alive()

    def log(self, text: str) -> None:
        """Add to the execution's log (``GET /v1/executions/{id}``), never to the service log.
        The first 50 entries are kept, each cut to 200 characters."""
        self._alive()
        if len(self._ex.log) >= LOG_ENTRIES:
            return
        entry = {"time": format_time(self._runner.clock.now()), "text": str(text)[:LOG_LENGTH]}
        self._ex.log.append(entry)
        self._runner.save_soon(self._ex)

    # ------------------------------------------------------------------ helpers

    def _alive(self) -> None:
        """A finished or cancelled execution's script doesn't go on."""
        if self._ex.finished or self._ex.cancel_reason is not None:
            raise asyncio.CancelledError

    async def _begin_step(self) -> int:
        self._alive()
        ex = self._ex
        if ex.failed_step is not None:
            ex.machine.fire(Trigger.STEP_FAIL, Guards(recoverable=True))  # recover
            ex.failed_step = None
        fault = ex.faults.at_step(ex.started_steps + 1)
        if fault is not None and not isinstance(fault, FailStepFault):
            # An injected prompt: the step doesn't start, and the script never goes on.
            await self._runner.prompt(ex, fault.text[:PROMPT_LENGTH])
            await asyncio.Future()  # until task.cancel
        ex.started_steps += 1
        assert ex.step_count is not None
        if ex.started_steps > ex.step_count:
            raise TooManyStepsError
        if fault is not None:
            self._fail(ex.started_steps, f"injected failure at step {ex.started_steps}")
        return ex.started_steps

    async def _verified(self, step: int) -> None:
        self._alive()
        await self._runner.step_verified(self._ex, step)

    def _fail(self, step: int, message: str) -> NoReturn:
        self._ex.failed_step = step
        log.debug(
            "Step failed",
            extra={
                "event.action": actions.STEP_FAILED,
                "labels": self._ex.labels(),
                "details": {"step": step},
            },
        )
        raise StepFailed(step, message)

    async def _load_params(self, step: int, params: dict[str, Any]) -> dict[str, Any]:
        """Check the load file and return the params to uplink (design.md §6.3)."""
        loadfile, version = params.get("loadfile"), params.get("schedule_version")
        load: LoadFile | None = None
        if set(params) == {"loadfile", "schedule_version"} and isinstance(loadfile, str):
            load = await asyncio.to_thread(read_load, self._runner.loads_dir, loadfile)
        if (
            load is None
            or load.scid != self._ex.scid
            or isinstance(version, bool)
            or load.schedule_version != version
        ):
            self._fail(step, LOAD_FILE_INVALID)
        return {
            "load_date": load.load_date.isoformat(),
            "schedule_version": load.schedule_version,
            "contact_count": len(load.contacts),
        }


def read_load(loads_dir: Path, loadfile: str) -> LoadFile | None:
    """The load file, if it is inside ``loads_dir`` and parses; else ``None``."""
    try:
        root = loads_dir.resolve()
        path = Path(loadfile)
        path = (path if path.is_absolute() else root / path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return None
        return LoadFile.from_wire(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
