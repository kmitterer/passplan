"""The procedure runner and ``ctx`` (design.md §6.3, §6.6), on a fake clock, Kafka and Redis."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from command_control.api import ExecutionView, get_execution
from command_control.faults import FaultRequest
from command_control.main import SERVICE, create_app
from command_control.procedures import ProcedureUnknownError, ScriptUnavailableError
from command_control.runner import Runner, restarted
from command_control.store import KEEP_FINISHED_S
from contracts import (
    CloudEvent,
    CommandAck,
    LoadFile,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    Telecommand,
    events,
)
from contracts.schedule import LoadContact
from fastapi.testclient import TestClient
from service_kit.fakes import FakeRedis, Recorder
from service_kit.problem import ProblemError
from service_kit.redis_keys import CommandControl
from service_kit.testing import offline_settings
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2027, 1, 4, 0, 10, tzinfo=UTC)
WALL = datetime(2026, 12, 21, 12, tzinfo=UTC)
SCID = "101"

TX_ON = b"""
STEPS = 2

async def run(ctx, args):
    await ctx.send("TX_ON")
    await ctx.wait_for("tx_state == 'on'", 10)
"""


@pytest.fixture
def histories(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """The transitions of each execution's TaskExecutionStates, kept when it is forgotten."""
    kept: dict[str, list[str]] = {}
    forget = Runner._forget

    def keep(self: Runner, ex: Any) -> None:
        kept[ex.execution_id] = list(ex.machine.history)
        forget(self, ex)

    monkeypatch.setattr(Runner, "_forget", keep)
    return kept


def script(body: str, steps: int = 1) -> bytes:
    lines = "\n".join("    " + line for line in body.strip().splitlines())
    return f"STEPS = {steps}\n\nasync def run(ctx, args):\n{lines}\n".encode()


class Harness:
    def __init__(self, scripts: dict[str, bytes], loads_dir: Path | None = None) -> None:
        self.wall = ManualWallClock(WALL)
        self.clock = SimClock(self.wall)
        self.clock.set_anchor(Anchor(T0, WALL, 1, False, 1))
        self.redis = FakeRedis()
        self.recorder = Recorder()
        self.scripts = scripts
        self.fetch_gate: asyncio.Event | None = None
        self.fetch_error: Exception | None = None
        self.offset = 0
        self.runner = self.new_runner(loads_dir or Path("."))

    def new_runner(self, loads_dir: Path) -> Runner:
        runner = Runner(
            self.clock,
            self.recorder,
            self.redis,  # type: ignore[arg-type]
            self.fetch,
            loads_dir=loads_dir,
        )
        runner.frame_grace_real_s = 0.0  # the fake wall clock: frames arrive at once
        return runner

    async def fetch(self, procedure_id: str) -> bytes:
        if self.fetch_gate is not None:
            await self.fetch_gate.wait()
        if self.fetch_error is not None:
            raise self.fetch_error
        if procedure_id not in self.scripts:
            raise ProcedureUnknownError(procedure_id)
        return self.scripts[procedure_id]

    async def start(self) -> None:
        await self.runner.start()
        await until(self.runner.ready.is_set)

    async def stop(self) -> None:
        await self.runner.stop()

    async def task_event(self, event_type: str, payload: Any) -> None:
        event = CloudEvent.build(
            type=event_type, source="passplan-executive", time=self.clock.now(), data=payload
        )
        self.offset += 1
        record = SimpleNamespace(topic="passplan.task.v1", partition=0, offset=self.offset)
        await self.runner.handle_task_event(event, record)

    async def execute(self, procedure_id: str, execution_id: str = "e-1", **arguments: Any) -> None:
        await self.task_event(
            events.TASK_EXECUTE,
            TaskExecute(
                scid=SCID,
                task_id="t-1",
                execution_id=execution_id,
                procedure_id=procedure_id,
                arguments=arguments,
                activity_id="a-1",
                kind="template",
                contact_execution_id="ce-1",
            ),
        )

    async def cancel(self, execution_id: str = "e-1", reason: str = "bound reached") -> None:
        await self.task_event(
            events.TASK_CANCEL,
            TaskCancel(scid=SCID, task_id="t-1", execution_id=execution_id, reason=reason),
        )

    async def run_for(self, seconds: float, tick: float = 0.25, frames: bool = False) -> None:
        """Let ``seconds`` of fake real time pass in small ticks; with ``frames``, an empty
        frame arrives at each tick (the SCID's frames are flowing)."""
        elapsed = 0.0
        while elapsed < seconds:
            self.wall.advance(tick)
            elapsed += tick
            if frames:
                self.frame()
            await settle()

    def frame(self, acks: list[CommandAck] | None = None, **values: Any) -> None:
        self.runner.on_frame(SCID, self.clock.now(), values, acks or [])

    def uplinked(self) -> list[Telecommand]:
        return [e.data_as(Telecommand) for e in self.recorder.of_type(events.TELECOMMAND_SEND)]

    def ack(self, result: str = "accepted", reason: str | None = None) -> None:
        last = self.uplinked()[-1]
        self.frame([CommandAck(command_id=last.command_id, result=result, reason=reason)])

    def finishes(self) -> list[TaskFinish]:
        return [e.data_as(TaskFinish) for e in self.recorder.of_type(events.TASK_FINISH)]

    def finish(self) -> TaskFinish:
        (finish,) = self.finishes()
        return finish

    def advances(self) -> list[int]:
        return [e.data_as(TaskAdvance).step for e in self.recorder.of_type(events.TASK_ADVANCE)]

    async def record(self, execution_id: str = "e-1") -> dict[str, Any]:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runner=self.runner)))
        view = await get_execution(execution_id, request)  # type: ignore[arg-type]
        ExecutionView.model_validate(view)
        return view


async def settle() -> None:
    for _ in range(30):
        await asyncio.sleep(0)


async def until(condition: Callable[[], bool], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


async def started(scripts: dict[str, bytes], loads_dir: Path | None = None) -> Harness:
    harness = Harness(scripts, loads_dir)
    await harness.start()
    return harness


# ---------------------------------------------------------------------- how an execution ends


async def test_tx_on_passes_with_begin_two_advances_and_finish() -> None:
    h = await started({"tx-on": TX_ON})
    await h.execute("tx-on")
    await until(lambda: len(h.uplinked()) == 1)
    assert h.recorder.types()[:2] == [events.TASK_BEGIN, events.TELECOMMAND_SEND]
    assert h.recorder.of_type(events.TASK_BEGIN)[0].data_as(TaskBegin).step_count == 2
    sent = h.uplinked()[0]
    assert (sent.scid, sent.command, sent.params, sent.execution_id) == (SCID, "TX_ON", {}, "e-1")
    h.ack()
    await settle()
    assert h.advances() == [1]
    await h.run_for(5)
    h.frame(tx_state="on")
    await settle()
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step) == ("pass", 2, None)
    assert finish.message == "completed 2 steps"
    assert h.advances() == [1, 2]
    record = await h.record()
    assert record["state"] == "complete"
    assert record["result"] == "pass"
    assert record["step"] == 2
    assert record["finished_at"] == "2027-01-04T00:10:05.000Z"
    assert "prompt" not in record
    assert "failed_step" not in record
    await h.stop()


async def test_events_carry_scid_key_and_the_execute_traceparent() -> None:
    h = await started({"tx-on": TX_ON})
    parent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    event = CloudEvent.build(
        type=events.TASK_EXECUTE,
        source="passplan-executive",
        time=T0,
        data=TaskExecute(
            scid=SCID,
            task_id="t-1",
            execution_id="e-1",
            procedure_id="tx-on",
            activity_id="a-1",
            kind="template",
            contact_execution_id="ce-1",
        ),
        traceparent=parent,
    )
    await h.runner.handle_task_event(event, SimpleNamespace(topic="t", partition=0, offset=7))
    await until(lambda: len(h.uplinked()) == 1)
    for topic, key, sent in h.recorder.sent:
        assert key == SCID
        assert sent.traceparent == parent
        assert topic in {"command-control.task.v1", "command-control.uplink.v1"}
    assert h.redis.strings[CommandControl.offset("t", 0)] == "7"
    await h.stop()


@pytest.mark.parametrize(
    ("body", "steps", "message", "history"),
    [
        ("await ctx.send('NOOP')", 3, "ended after step 1 of 3", ["loaded", "nextStep"]),
        ("return", 2, "ended after step 0 of 2", ["loaded"]),
        (
            "try:\n    await ctx.wait_for('x == 1', 1)\nexcept ctx.StepFailed:\n    pass",
            2,
            "ended after step 1 of 2",
            ["loaded", "recover"],
        ),
    ],
)
async def test_run_returns_early(
    body: str, steps: int, message: str, history: list[str], histories: dict[str, list[str]]
) -> None:
    h = await started({"p": script(body, steps)})
    await h.execute("p")
    if "NOOP" in body:
        await until(lambda: bool(h.uplinked()))
        h.ack()
    await h.run_for(1.5)
    finish = h.finish()
    assert (finish.result, finish.message, finish.failed_step) == ("fail", message, None)
    assert histories["e-1"] == [*history, "endedEarly"]  # RunEnd
    await h.stop()


async def test_a_step_past_steps_fails(histories: dict[str, list[str]]) -> None:
    h = await started({"p": script("await ctx.send('NOOP')\nawait ctx.send('NOOP')", 1)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    finish = h.finish()
    assert (finish.result, finish.step, finish.message) == ("fail", 1, "more steps than STEPS")
    assert finish.failed_step is None
    assert len(h.uplinked()) == 1
    assert histories["e-1"][-1] == "tooManySteps"  # StepOverrun
    await h.stop()


async def test_uncaught_step_failure_carries_failed_step_and_message(
    histories: dict[str, list[str]],
) -> None:
    h = await started({"p": script("await ctx.send('NOOP')\nawait ctx.wait_for('x == 1', 2.5)", 2)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(3)
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step) == ("fail", 1, 2)
    assert finish.message == "condition not met within 2.5 s"
    assert histories["e-1"] == ["loaded", "nextStep", "failed"]
    await h.stop()


@pytest.mark.parametrize(
    ("body", "name"),
    [
        ("raise ValueError('secret argument 42')", "ValueError"),
        ("1 / 0", "ZeroDivisionError"),
        ("raise asyncio.CancelledError", "CancelledError"),
        ("raise SystemExit(3)", "SystemExit"),
        ("raise KeyboardInterrupt", "KeyboardInterrupt"),
        ("raise GeneratorExit", "GeneratorExit"),
        ("class Odd(BaseException):\n    pass\nraise Odd", "Odd"),
        ("import sys\nsys.exit()", "SystemExit"),
        (
            "try:\n    await ctx.wait_for('x == 1', 1)\n"
            "except ctx.StepFailed:\n    raise SystemExit",
            "SystemExit",
        ),
    ],
)
async def test_any_other_exception_is_a_script_error(
    body: str, name: str, histories: dict[str, list[str]]
) -> None:
    source = b"import asyncio\n" + script(body)
    h = await started({"p": source})
    await h.execute("p")
    await h.run_for(1.25)
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.message, finish.failed_step) == (
        "fail",
        f"script error: {name}",
        None,
    )
    assert h.runner.executions == {}
    expected = (
        ["loaded", "recover", "scriptError"] if "StepFailed" in body else ["loaded", "scriptError"]
    )
    assert histories["e-1"] == expected  # ScriptError
    # The service carries on: the next execution runs.
    h.scripts["q"] = script("await ctx.send('NOOP')")
    await h.execute("q", "e-2")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    assert [f.result for f in h.finishes()] == ["fail", "pass"]
    await h.stop()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ProcedureUnknownError("x"), "procedure unknown"),
        (ScriptUnavailableError("x"), "script unavailable"),
    ],
)
async def test_fetch_failures(error: Exception, message: str) -> None:
    h = await started({})
    h.fetch_error = error
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step, finish.message) == (
        "fail",
        0,
        None,
        message,
    )
    assert events.TASK_BEGIN not in h.recorder.types()
    await h.stop()


@pytest.mark.parametrize(
    "source",
    [
        b"async def run(ctx, args):\n    pass\n",
        b"STEPS = 0\nasync def run(ctx, args):\n    pass\n",
        b"STEPS = True\nasync def run(ctx, args):\n    pass\n",
        b"STEPS = 1.0\nasync def run(ctx, args):\n    pass\n",
        b"STEPS = 1\ndef run(ctx, args):\n    pass\n",
        b"STEPS = 1\nasync def run(ctx):\n    pass\n",
        b"STEPS = 1\n",
        b"STEPS = (\n",
        b"\xff\xfe",
        b"raise SystemExit\n",
        b"raise KeyboardInterrupt\n",
        b"class Odd(BaseException): pass\nraise Odd\n",
    ],
)
async def test_invalid_scripts(source: bytes) -> None:
    h = await started({"p": source})
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.message, finish.failed_step) == ("fail", "script invalid", None)
    await h.stop()


# ---------------------------------------------------------------------- ctx.send


async def test_rejected_command() -> None:
    h = await started({"p": script("await ctx.send('FOO_BAR')")})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack("rejected", "unknown-command")
    await settle()
    finish = h.finish()
    assert (finish.failed_step, finish.message) == (1, "command rejected: unknown-command")
    await h.stop()


async def test_command_not_verified_within_30_s() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    await h.run_for(29.5)
    assert h.finishes() == []
    await h.run_for(0.75)
    assert h.finish().message == "command not verified within 30 s"
    await h.stop()


async def test_an_ack_for_another_command_does_not_verify() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.frame([CommandAck(command_id="other", result="accepted")])
    await settle()
    assert h.advances() == []
    h.ack()
    await settle()
    assert h.finish().result == "pass"
    await h.stop()


@pytest.mark.parametrize("command", ["tx_on", "1ABC", "", "A" * 33, "TX ON"])
async def test_malformed_command_name_is_not_uplinked(command: str) -> None:
    h = await started({"p": script(f"await ctx.send({command!r})")})
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    assert h.finish().message == "invalid command"
    assert h.uplinked() == []
    await h.stop()


async def test_params_that_are_not_json_fail_the_step() -> None:
    h = await started({"p": script("await ctx.send('NOOP', when=object())")})
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    assert (h.finish().failed_step, h.finish().message) == (1, "invalid params")
    assert h.uplinked() == []
    await h.stop()


async def test_params_are_uplinked() -> None:
    h = await started({"p": script("await ctx.send('SET_HEATER', state=args['state'])")})
    await h.execute("p", state="on")
    await until(lambda: len(h.uplinked()) == 1)
    assert h.uplinked()[0].params == {"state": "on"}
    await h.stop()


async def test_ground_commands_verify_at_once_and_set_values_later() -> None:
    body = "await ctx.send('GEP_CHECK')\nawait ctx.wait_for('gep_ready == true', 8)"
    h = await started({"p": script(body, 2)})
    await h.execute("p")
    await until(lambda: h.advances() == [1])
    assert h.uplinked() == []
    await h.run_for(4.75)
    assert h.finishes() == []
    await h.run_for(0.5)
    assert h.finish().result == "pass"
    await h.stop()


async def test_ground_values_belong_to_the_execution() -> None:
    first = "await ctx.send('ARCHIVE_TELEMETRY')\nawait ctx.wait_for('archive_done == true', 15)"
    second = "await ctx.wait_for('archive_done == true', 12)"
    h = await started({"a": script(first, 2), "b": script(second)})
    await h.execute("a", "e-1")
    await h.execute("b", "e-2")
    await h.run_for(12.5)
    results = {f.execution_id: (f.result, f.message) for f in h.finishes()}
    assert results == {
        "e-1": ("pass", "completed 2 steps"),
        "e-2": ("fail", "condition not met within 12 s"),
    }
    await h.stop()


def load_file(tmp_path: Path, scid: str = SCID, version: int = 4) -> str:
    load = LoadFile(
        scid=scid,
        load_date=date(2027, 1, 4),
        schedule_version=version,
        contacts=[
            LoadContact(
                contact_id="c-0000000000000001",
                aos=T0,
                los=T0 + timedelta(minutes=10),
                antenna="SVB-1",
            )
        ],
    )
    path = tmp_path / scid / "2027-01-04.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(load.to_wire()), encoding="utf-8")
    return f"{scid}/2027-01-04.json"


async def test_load_spc_uplinks_the_load_summary(tmp_path: Path) -> None:
    relative = load_file(tmp_path)
    body = "await ctx.send('LOAD_SPC', loadfile=args['loadfile'], schedule_version=4)"
    h = await started({"p": script(body)}, tmp_path)
    await h.execute("p", loadfile=relative)
    await until(lambda: len(h.uplinked()) == 1)
    assert h.uplinked()[0].params == {
        "load_date": "2027-01-04",
        "schedule_version": 4,
        "contact_count": 1,
    }
    await h.stop()


@pytest.mark.parametrize(
    ("loadfile", "version", "scid"),
    [
        ("{relative}", 5, SCID),  # another version
        ("{relative}", True, SCID),
        ("{relative}", 4, "102"),  # another spacecraft's file
        ("missing.json", 4, SCID),
        ("../outside.json", 4, SCID),
        ("{absolute_outside}", 4, SCID),
        ("{garbage}", 4, SCID),
    ],
)
async def test_load_spc_with_an_invalid_load_file(
    tmp_path: Path, loadfile: str, version: object, scid: str
) -> None:
    loads = tmp_path / "loads"
    loads.mkdir()
    relative = load_file(loads, scid)
    outside = tmp_path / "outside.json"
    outside.write_text((loads / relative).read_text(), encoding="utf-8")
    garbage = loads / "garbage.json"
    garbage.write_text("{not json", encoding="utf-8")
    name = loadfile.format(relative=relative, absolute_outside=outside, garbage="garbage.json")
    body = f"await ctx.send('LOAD_SPC', loadfile={name!r}, schedule_version={version!r})"
    h = await started({"p": script(body)}, loads)
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    assert (h.finish().failed_step, h.finish().message) == (1, "load file invalid")
    assert h.uplinked() == []
    await h.stop()


# ---------------------------------------------------------------------- ctx.wait_for


async def test_values_sampled_before_the_step_began_never_verify_it() -> None:
    body = "await ctx.sleep(2)\nawait ctx.wait_for('tx_state == \"on\"', 10)"
    h = await started({"p": script(body)})
    await h.execute("p")
    await settle()
    h.frame(tx_state="on")  # before the step began
    await h.run_for(2)
    assert h.finishes() == []
    h.frame(tx_state="off")
    await h.run_for(1)
    h.frame(battery_soc=50)  # no tx_state: doesn't hold
    await settle()
    assert h.finishes() == []
    h.frame(tx_state="on")
    await settle()
    assert h.finish().result == "pass"
    await h.stop()


TX_OFF = b"""
STEPS = 2

async def run(ctx, args):
    await ctx.send("TX_OFF")
    await ctx.wait_for("tx_state == 'off'", 10)
"""


@pytest.mark.parametrize("frame_first", [False, True])
async def test_a_frame_between_the_send_and_its_late_ack_verifies_the_wait(
    frame_first: bool,
) -> None:
    """Issue #24: the only tx_state off frame is sampled after TX_OFF was sent but reaches
    command-control after the ack (or before it): the wait window starts at the send."""
    h = await started({"tx-off": TX_OFF})
    await h.execute("tx-off")
    await until(lambda: len(h.uplinked()) == 1)
    await h.run_for(3)
    sampled = h.clock.now()  # on board: the off frame, 3 s after the command
    await h.run_for(3)  # ground's lag
    if frame_first:
        h.runner.on_frame(SCID, sampled, {"tx_state": "off"}, [])
        h.ack()
    else:
        h.ack()
        await settle()
        assert h.advances() == [1]
        h.runner.on_frame(SCID, sampled, {"tx_state": "off"}, [])
    await settle()
    assert (h.finish().result, h.finish().step) == ("pass", 2)
    await h.stop()


async def test_a_frame_sampled_before_the_send_never_verifies_the_wait() -> None:
    h = await started({"tx-off": TX_OFF})
    await h.execute("tx-off")
    await until(lambda: len(h.uplinked()) == 1)
    before = h.clock.now() - timedelta(seconds=1)
    await h.run_for(2)
    h.ack()
    await settle()
    h.runner.on_frame(SCID, before, {"tx_state": "off"}, [])
    await h.run_for(5)
    assert h.finishes() == []
    await h.run_for(6)
    assert h.finish().message == "condition not met within 10 s"
    await h.stop()


async def test_without_a_send_the_window_starts_at_the_wait_step() -> None:
    body = "await ctx.sleep(2)\nawait ctx.wait_for('tx_state == \"off\"', 5)"
    h = await started({"p": script(body)})
    await h.execute("p")
    await settle()
    h.frame(tx_state="off")  # after the execution began, before the wait step
    await h.run_for(2.5)
    assert h.finishes() == []
    h.frame(tx_state="off")
    await settle()
    assert h.finish().result == "pass"
    await h.stop()


async def test_the_window_moves_to_the_latest_send() -> None:
    body = (
        "await ctx.send('TX_ON')\n"
        "await ctx.sleep(2)\n"
        "await ctx.send('TX_OFF')\n"
        "await ctx.wait_for('tx_state == \"on\"', 5)"
    )
    h = await started({"p": script(body, steps=3)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.frame(tx_state="on")  # after TX_ON, before TX_OFF
    h.ack()
    await h.run_for(2.5)
    await until(lambda: len(h.uplinked()) == 2)
    h.ack()
    await h.run_for(6)
    assert h.finish().message == "condition not met within 5 s"
    await h.stop()


async def test_a_frame_sampled_as_the_step_begins_counts() -> None:
    h = await started({"p": script("await ctx.wait_for('battery_soc >= 20', 5)")})
    await h.execute("p")
    await settle()
    h.frame(battery_soc=20.0)
    await settle()
    assert h.finish().result == "pass"
    await h.stop()


@pytest.mark.parametrize(
    ("condition", "seconds"),
    [
        ("tx_state = 'on'", 10),
        ("", 10),
        ("x == 1 and y == 2", 10),
        ("x == 1", 0),
        ("x == 1", -3),
        ("x == 1", "10"),
        ("x == 1", "float('nan')"),
    ],
)
async def test_invalid_condition(condition: str, seconds: object) -> None:
    literal = seconds if isinstance(seconds, str) and "nan" in seconds else repr(seconds)
    h = await started({"p": script(f"await ctx.wait_for({condition!r}, {literal})")})
    await h.execute("p")
    await until(lambda: bool(h.finishes()))
    assert (h.finish().failed_step, h.finish().message) == (1, "invalid condition")
    await h.stop()


async def test_timeouts_follow_simulated_time_and_pause() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 3)")})
    await h.execute("p")
    await settle()
    h.clock.set_anchor(Anchor(h.clock.now(), h.wall.now(), 1, True, 2))  # paused
    await h.run_for(10)
    assert h.finishes() == []
    h.clock.set_anchor(Anchor(h.clock.now(), h.wall.now(), 1, False, 3))
    await h.run_for(3.25)
    assert h.finish().message == "condition not met within 3 s"
    await h.stop()


# ---------------------------------------------------------------------- recover and prompt


async def test_a_caught_failure_recovers_and_the_script_goes_on() -> None:
    body = """
try:
    await ctx.wait_for('x == 1', 1)
except ctx.StepFailed as failure:
    ctx.log(f"step {failure.step}: {failure.message}")
await ctx.send('NOOP')
"""
    h = await started({"p": script(body, 2)})
    await h.execute("p")
    await h.run_for(1.25)
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    finish = h.finish()
    assert (finish.result, finish.step) == ("pass", 2)
    assert h.advances() == [2]
    record = await h.record()
    assert [entry["text"] for entry in record["log"]] == ["step 1: condition not met within 1 s"]
    await h.stop()


THRUSTER_BURN = b"""
STEPS = 2

async def run(ctx, args):
    await ctx.send("THRUSTER_BURN")
    try:
        await ctx.wait_for("burn_complete == true", 75)
    except ctx.StepFailed:
        await ctx.prompt("Burn not confirmed. " + "x" * 600)
"""


async def test_prompt_after_failure_then_cancel(histories: dict[str, list[str]]) -> None:
    h = await started({"p": THRUSTER_BURN})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(75.25)
    (prompted,) = h.recorder.of_type(events.TASK_PROMPT_REQUEST)
    prompt = prompted.data_as(TaskPrompt)
    assert prompt.failed_step == 2
    assert len(prompt.text) == 500
    record = await h.record()
    assert record["state"] == "prompting"
    assert record["prompt"] == {"prompt_id": prompt.prompt_id, "text": prompt.text}
    await h.run_for(600)
    assert h.finishes() == []  # a prompt waits until cancelled
    await h.cancel(reason="operator answered")
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step, finish.message) == (
        "cancelled",
        1,
        "cancelled: operator answered",
    )
    record = await h.record()
    assert record["state"] == "complete"
    assert "prompt" not in record
    assert histories["e-1"] == ["loaded", "nextStep", "prompt", "cancelledRunning"]
    await h.stop()


async def test_thruster_burn_passes_without_a_prompt() -> None:
    h = await started({"p": THRUSTER_BURN})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(60)
    h.frame(burn_complete=True)
    await settle()
    assert h.finish().result == "pass"
    assert h.recorder.of_type(events.TASK_PROMPT_REQUEST) == []
    await h.stop()


async def test_a_prompt_without_a_failure_has_no_failed_step() -> None:
    h = await started({"p": script("await ctx.prompt('Go?')")})
    await h.execute("p")
    await until(lambda: bool(h.recorder.of_type(events.TASK_PROMPT_REQUEST)))
    prompt = h.recorder.of_type(events.TASK_PROMPT_REQUEST)[0].data_as(TaskPrompt)
    assert prompt.failed_step is None
    assert h.runner.executions["e-1"].machine.history == ["loaded", "promptWithoutFailure"]
    await h.stop()


# ---------------------------------------------------------------------- ctx.log and others


async def test_log_keeps_the_first_50_entries_cut_to_200() -> None:
    body = """
for n in range(60):
    ctx.log(str(n) * 300 if n == 0 else str(n))
    await ctx.sleep(1)
await ctx.send('NOOP')
"""
    h = await started({"p": script(body)})
    await h.execute("p")
    await settle()
    await h.run_for(61)
    await until(lambda: len(h.uplinked()) == 1)
    record = await h.record()
    log = record["log"]
    assert len(log) == 50
    assert log[0] == {"time": "2027-01-04T00:10:00.000Z", "text": "0" * 200}
    assert log[49]["text"] == "49"
    assert log[1]["time"] == "2027-01-04T00:10:01.000Z"
    await h.stop()


async def test_ctx_attributes() -> None:
    body = "ctx.log(f'{ctx.scid} {ctx.task_id} {ctx.execution_id}')\nawait ctx.send('NOOP')"
    h = await started({"p": script(body)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    assert (await h.record())["log"][0]["text"] == "101 t-1 e-1"
    await h.stop()


async def test_log_text_never_reaches_the_service_log(caplog: pytest.LogCaptureFixture) -> None:
    body = "ctx.log('SECRET-ARGUMENT')\nawait ctx.wait_for('x == 1', 1)"
    h = await started({"p": script(body)})
    caplog.set_level("DEBUG")
    await h.execute("p", password="SECRET-VALUE")
    await h.run_for(1.25)
    assert h.finish().result == "fail"
    assert "SECRET" not in caplog.text
    for entry in caplog.records:
        assert "SECRET" not in json.dumps(entry.__dict__, default=str)
    await h.stop()


# ---------------------------------------------------------------------- cancels


async def test_cancel_while_requested() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    h.fetch_gate = asyncio.Event()
    await h.execute("p")
    await settle()
    assert (await h.record())["state"] == "requested"
    await h.cancel()
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step, finish.message) == (
        "cancelled",
        0,
        "cancelled: bound reached",
    )
    h.fetch_gate.set()
    await settle()
    assert h.recorder.of_type(events.TASK_BEGIN) == []
    assert len(h.finishes()) == 1
    await h.stop()


async def test_cancel_while_running() -> None:
    h = await started({"p": script("await ctx.send('NOOP')\nawait ctx.wait_for('x == 1', 60)", 2)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    await h.cancel()
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step) == ("cancelled", 1, None)
    await h.run_for(70)
    assert len(h.finishes()) == 1
    await h.stop()


@pytest.mark.req("REQ-064")
async def test_cancel_waits_at_most_2_s_for_a_script_that_ignores_it() -> None:
    body = """
try:
    await ctx.wait_for('x == 1', 60)
except asyncio.CancelledError:
    for _ in range(60):  # 3 s (real) to unwind
        await asyncio.sleep(0.05)
"""
    h = await started({"p": b"import asyncio\n" + script(body)})
    await h.execute("p")
    await settle()
    loop = asyncio.get_running_loop()
    began = loop.time()
    await h.cancel()
    await until(lambda: bool(h.finishes()), seconds=4)
    assert 1.9 <= loop.time() - began < 3.5
    assert h.finish().result == "cancelled"
    await h.stop()


@pytest.mark.req("REQ-064")
async def test_what_a_script_does_after_its_cancelled_finish_is_dropped() -> None:
    """D-30: after the cancelled ``task.finish``, the script's sends, prompts and logs
    publish nothing more for the execution."""
    body = """
try:
    await ctx.wait_for('x == 1', 60)
except asyncio.CancelledError:
    for _ in range(50):  # 2.5 s (real), past the 2 s cancel wait
        await asyncio.sleep(0.05)
for call in (lambda: ctx.send('NOOP'), lambda: ctx.prompt('go on?')):
    try:
        await call()
    except asyncio.CancelledError:
        pass
"""
    h = await started({"p": b"import asyncio\n" + script(body, 2)})
    await h.execute("p")
    await settle()
    await h.cancel()
    await until(lambda: bool(h.finishes()), seconds=4)
    assert h.finish().result == "cancelled"
    await asyncio.sleep(1.0)  # real: the script wakes and tries to go on
    await settle()
    assert len(h.finishes()) == 1
    assert h.uplinked() == []
    assert h.advances() == []
    assert h.recorder.of_type(events.TASK_PROMPT_REQUEST) == []
    await h.stop()


async def test_cancel_after_finish_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    caplog.set_level("INFO")
    await h.cancel()
    await settle()
    assert [f.result for f in h.finishes()] == ["pass"]
    assert any(getattr(r, "event.action", None) == "cancel-after-finish" for r in caplog.records)
    await h.stop()


async def test_cancel_for_an_unknown_execution_is_recorded(
    histories: dict[str, list[str]],
) -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    await h.cancel("e-9", "early")
    assert histories["e-9"] == ["cancelledEarly"]  # created in requested (D-37)
    finish = h.finish()
    assert (finish.result, finish.step, finish.message) == (
        "cancelled",
        0,
        "cancelled before execute",
    )
    record = await h.record("e-9")
    assert record["state"] == "complete"
    assert record["result"] == "cancelled"
    assert (record["scid"], record["task_id"]) == (SCID, "t-1")
    assert "procedure_id" not in record
    assert "arguments" not in record
    await h.execute("p", "e-9")
    await settle()
    assert h.recorder.of_type(events.TASK_BEGIN) == []
    await h.stop()


async def test_a_second_cancel_is_ignored() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 60)")})
    await h.execute("p")
    await settle()
    await h.cancel(reason="first")
    await h.cancel(reason="second")
    await until(lambda: bool(h.finishes()))
    await settle()
    assert [f.message for f in h.finishes()] == ["cancelled: first"]
    await h.stop()


# ---------------------------------------------------------------------- duplicates, records


@pytest.mark.req("REQ-030")
async def test_duplicate_execute_is_ignored_while_running_and_after_finish(
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    caplog.set_level("INFO")
    await h.execute("p")
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    await h.execute("p")
    await settle()
    assert len(h.recorder.of_type(events.TASK_BEGIN)) == 1
    assert len(h.finishes()) == 1
    duplicates = [
        r for r in caplog.records if getattr(r, "event.action", None) == "execution-duplicate"
    ]
    assert len(duplicates) == 2
    # Another process (a restart) knows it from Redis.
    h.runner = h.new_runner(Path("."))
    await h.start()
    await h.execute("p")
    await settle()
    assert len(h.recorder.of_type(events.TASK_BEGIN)) == 1
    await h.stop()


async def test_record_ttl_none_while_running_24_h_once_finished() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    key = CommandControl.execution("e-1")
    assert key not in h.redis.ttls
    assert h.redis.sets[CommandControl.EXECUTIONS_ACTIVE] == {"e-1"}
    stored = await h.record()
    assert (stored["state"], stored["procedure_id"], stored["step"], stored["step_count"]) == (
        "running",
        "p",
        0,
        1,
    )
    h.ack()
    await settle()
    assert h.redis.ttls[key] == KEEP_FINISHED_S
    assert not h.redis.sets.get(CommandControl.EXECUTIONS_ACTIVE)
    await h.stop()


async def test_unknown_execution_is_404() -> None:
    h = await started({})
    with pytest.raises(ProblemError) as raised:
        await h.record("nope")
    assert raised.value.status == 404
    await h.stop()


async def test_invalid_task_events_are_rejected_and_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = await started({})
    caplog.set_level("INFO")
    event = CloudEvent.build(
        type=events.TASK_CANCEL,
        source="x",
        time=T0,
        data=TaskCancel(scid=SCID, task_id="t-1", execution_id="e-1", reason="r"),
    )
    bad = CloudEvent.model_validate(event.model_dump() | {"data": {"scid": SCID}})
    await h.runner.handle_task_event(bad, SimpleNamespace(topic="t", partition=0, offset=3))
    other = CloudEvent.model_validate(event.model_dump() | {"type": "passplan.task.stall.v1"})
    await h.runner.handle_task_event(other, SimpleNamespace(topic="t", partition=0, offset=4))
    assert h.recorder.sent == []
    assert [getattr(r, "event.action", None) for r in caplog.records].count("event-rejected") == 1
    assert h.redis.strings[CommandControl.offset("t", 0)] == "4"
    await h.stop()


# ---------------------------------------------------------------------- restart


@pytest.mark.parametrize(
    ("state", "transition"),
    [
        ("requested", "interruptedRequested"),
        ("running", "interruptedRunning"),
        ("prompting", "interruptedRunning"),
    ],
)
def test_a_restart_fires_executor_restart(state: str, transition: str) -> None:
    assert restarted(state) == transition


@pytest.mark.req("REQ-064")
async def test_restart_finishes_incomplete_executions(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    h = await started({"p": script("await ctx.send('NOOP')\nawait ctx.wait_for('x == 1', 60)", 2)})
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    await h.stop()  # the process goes away mid-step
    assert h.finishes() == []
    h.runner = h.new_runner(Path("."))
    await h.start()
    finish = h.finish()
    assert (finish.result, finish.step, finish.message) == ("fail", 1, "interrupted by restart")
    assert finish.failed_step is None
    record = await h.record()
    assert (record["state"], record["result"], record["message"]) == (
        "complete",
        "fail",
        "interrupted by restart",
    )
    assert h.redis.ttls[CommandControl.execution("e-1")] == KEEP_FINISHED_S
    interrupted = [
        r for r in caplog.records if r.getMessage() == "Execution interrupted by restart"
    ]
    assert [r.details for r in interrupted] == [{"transition": "interruptedRunning"}]
    # A second restart doesn't finish it again.
    h.runner = h.new_runner(Path("."))
    await h.start()
    assert len(h.finishes()) == 1
    await h.stop()


async def test_publishing_is_retried() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    h.recorder.fail = 1
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1, seconds=10)
    assert h.recorder.types()[0] == events.TASK_BEGIN
    await h.stop()


async def test_many_executions_at_once_for_one_spacecraft() -> None:
    h = await started({"p": script("await ctx.wait_for('tx_state == \"on\"', 10)")})
    for n in range(5):
        await h.execute("p", f"e-{n}")
    await settle()
    h.frame(tx_state="on")
    await settle()
    assert sorted(f.execution_id for f in h.finishes()) == [f"e-{n}" for n in range(5)]
    assert {f.result for f in h.finishes()} == {"pass"}
    await h.stop()


# ---------------------------------------------------------------------- final state first (#10)


async def test_the_final_state_is_saved_before_task_finish_is_published() -> None:
    h = await started({"p": script("ctx.log('a')\nctx.log('b')\nawait ctx.send('NOOP')")})
    seen: list[tuple[str, dict[str, Any], bool]] = []
    publish = h.recorder.publish

    async def checking(topic: str, key: str, event: CloudEvent) -> None:
        if event.type == events.TASK_FINISH:
            stored = h.redis.hashes[CommandControl.execution("e-1")]
            seen.append(
                (
                    json.loads(stored["state"]),
                    await h.record(),
                    "e-1" in h.redis.sets.get(CommandControl.EXECUTIONS_ACTIVE, set()),
                )
            )
        await publish(topic, key, event)

    h.recorder.publish = checking  # type: ignore[method-assign]
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    ((stored_state, view, active),) = seen
    assert stored_state == "complete"
    assert (view["state"], view["result"]) == ("complete", "pass")
    assert active  # until published
    assert not h.redis.sets.get(CommandControl.EXECUTIONS_ACTIVE)
    assert h.runner.executions == {}
    record = await h.record()
    assert [entry["text"] for entry in record["log"]] == ["a", "b"]
    assert h.redis.ttls[CommandControl.execution("e-1")] == KEEP_FINISHED_S
    await h.stop()


@pytest.mark.req("REQ-064")
async def test_a_restart_publishes_a_saved_but_unpublished_finish() -> None:
    h = Harness({})
    key = CommandControl.execution("e-7")
    fields = {
        "execution_id": "e-7",
        "task_id": "t-7",
        "scid": SCID,
        "procedure_id": "p",
        "state": "complete",
        "step": 1,
        "step_count": 2,
        "result": "fail",
        "failed_step": 2,
        "message": "condition not met within 10 s",
        "requested_at": "2027-01-04T00:09:00.000Z",
        "finished_at": "2027-01-04T00:09:30.000Z",
        "traceparent": None,
    }
    h.redis.hashes[key] = {name: json.dumps(value) for name, value in fields.items()}
    h.redis.sets[CommandControl.EXECUTIONS_ACTIVE] = {"e-7"}
    await h.start()
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step, finish.message) == (
        "fail",
        1,
        2,
        "condition not met within 10 s",
    )
    assert not h.redis.sets[CommandControl.EXECUTIONS_ACTIVE]
    await h.stop()


# ---------------------------------------------------------------------- faults (design.md §6.7)


def inject(h: Harness, **body: Any) -> str:
    fault = FaultRequest.model_validate({"scid": SCID, "procedure_id": "p"} | body).fault()
    assert not isinstance(fault, type(None))
    return h.runner.inject(fault)  # type: ignore[arg-type]


TWO_NOOPS = script("await ctx.send('NOOP')\nawait ctx.send('NOOP')", 2)


async def test_fault_fail_step_fails_that_step_as_it_begins() -> None:
    h = await started({"p": TWO_NOOPS})
    inject(h, kind="fail-step", step=2)
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step, finish.failed_step, finish.message) == (
        "fail",
        1,
        2,
        "injected failure at step 2",
    )
    assert len(h.uplinked()) == 1  # step 2 never sent its command
    await h.stop()


async def test_fault_fail_step_on_a_send_sends_nothing_and_leaves_the_window() -> None:
    """A fail-step on a send step doesn't perform it (§6.7): nothing is uplinked and the
    wait window (issue #24) doesn't move; the step after a wait still verifies normally."""
    body = (
        "await ctx.send('TX_OFF')\n"
        "try:\n"
        "    await ctx.send('TX_ON')\n"
        "except ctx.StepFailed:\n"
        "    pass\n"
        "await ctx.wait_for('tx_state == \"off\"', 10)"
    )
    h = await started({"p": script(body, steps=3)})
    inject(h, kind="fail-step", step=2)
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    await h.run_for(1)
    sampled = h.clock.now()  # after TX_OFF was sent, before the failed step
    await h.run_for(1)
    h.ack()
    await settle()
    assert len(h.uplinked()) == 1  # the failed TX_ON was never sent
    h.runner.on_frame(SCID, sampled, {"tx_state": "off"}, [])
    await settle()
    finish = h.finish()
    assert (finish.result, finish.step) == ("pass", 3)
    await h.stop()


async def test_fault_stall_advance_keeps_the_send_window() -> None:
    """A stalled task.advance delays only the event: the wait after the send still accepts
    the frame the command caused (issue #24)."""
    h = await started({"tx-off": TX_OFF})
    inject(h, kind="stall", phase="advance", seconds=5)
    await h.execute("tx-off")
    await until(lambda: len(h.uplinked()) == 1)
    await h.run_for(1)
    sampled = h.clock.now()
    h.ack()
    h.runner.on_frame(SCID, sampled, {"tx_state": "off"}, [])
    await h.run_for(6)
    await settle()
    assert (h.finish().result, h.finish().step) == ("pass", 2)
    await h.stop()


async def test_fault_fail_step_can_be_caught_and_applies_to_the_next_execution_only() -> None:
    body = """
try:
    await ctx.send('NOOP')
except ctx.StepFailed as failure:
    ctx.log(failure.message)
await ctx.send('NOOP')
"""
    h = await started({"p": script(body, 2), "q": script("await ctx.send('NOOP')")})
    inject(h, kind="fail-step", step=1)
    inject(h, kind="fail-step", step=1, scid="102")  # another spacecraft: not bound
    await h.execute("q", "e-0")  # another procedure: not bound
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.execute("p", "e-1")
    await until(lambda: len(h.uplinked()) == 2)
    h.ack()
    await h.execute("p", "e-2")  # the fault is used up
    await until(lambda: len(h.uplinked()) == 3)
    h.ack()
    await until(lambda: len(h.uplinked()) == 4)
    h.ack()
    await until(lambda: len(h.finishes()) == 3)
    assert [(f.execution_id, f.result) for f in h.finishes()] == [
        ("e-0", "pass"),
        ("e-1", "pass"),
        ("e-2", "pass"),
    ]
    record = await h.record("e-1")
    assert [entry["text"] for entry in record["log"]] == ["injected failure at step 1"]
    assert "log" not in await h.record("e-2")
    await h.stop()


async def test_fault_count_and_a_fault_after_execute_is_not_bound() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 5)")})
    await h.execute("p", "e-1")
    await settle()
    inject(h, kind="fail-step", step=1, count=2)  # after e-1 was requested
    for execution_id in ("e-2", "e-3", "e-4"):
        await h.execute("p", execution_id)
    await settle()
    failed = {f.execution_id for f in h.finishes()}
    assert failed == {"e-2", "e-3"}
    await h.run_for(5.25)
    assert {f.execution_id: f.message for f in h.finishes()} == {
        "e-2": "injected failure at step 1",
        "e-3": "injected failure at step 1",
        "e-1": "condition not met within 5 s",
        "e-4": "condition not met within 5 s",
    }
    await h.stop()


async def test_fault_prompt_prompts_instead_of_the_step() -> None:
    h = await started({"p": TWO_NOOPS})
    inject(h, kind="prompt", step=2, text="Injected: go on?")
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await until(lambda: bool(h.recorder.of_type(events.TASK_PROMPT_REQUEST)))
    prompt = h.recorder.of_type(events.TASK_PROMPT_REQUEST)[0].data_as(TaskPrompt)
    assert (prompt.text, prompt.failed_step) == ("Injected: go on?", None)
    record = await h.record()
    assert (record["state"], record["step"]) == ("prompting", 1)
    assert h.runner.executions["e-1"].started_steps == 1  # step 2 never started
    await h.run_for(120)
    assert h.finishes() == []
    assert len(h.uplinked()) == 1
    await h.cancel(reason="operator answered")
    await until(lambda: bool(h.finishes()))
    assert (h.finish().result, h.finish().message) == ("cancelled", "cancelled: operator answered")
    await h.stop()


async def test_fault_prompt_after_a_caught_failure_has_no_failed_step() -> None:
    body = """
try:
    await ctx.wait_for('x == 1', 1)
except ctx.StepFailed:
    pass
await ctx.send('NOOP')
"""
    h = await started({"p": script(body, 2)})
    inject(h, kind="prompt", step=2, text="Injected")
    await h.execute("p")
    await h.run_for(1.25)
    await until(lambda: bool(h.recorder.of_type(events.TASK_PROMPT_REQUEST)))
    prompt = h.recorder.of_type(events.TASK_PROMPT_REQUEST)[0].data_as(TaskPrompt)
    assert prompt.failed_step is None
    assert h.runner.executions["e-1"].machine.history == [
        "loaded",
        "recover",
        "promptWithoutFailure",
    ]
    await h.stop()


async def test_fault_stall_begin_holds_task_begin_and_a_cancel_meanwhile_stops_it() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    inject(h, kind="stall", phase="begin", seconds=10)
    await h.execute("p", "e-1")
    await h.run_for(9.5)
    assert h.recorder.of_type(events.TASK_BEGIN) == []
    assert h.uplinked() == []
    assert (await h.record("e-1"))["state"] == "requested"
    await h.run_for(0.75)
    await until(lambda: len(h.uplinked()) == 1)
    begin = h.recorder.of_type(events.TASK_BEGIN)[0]
    assert T0 + timedelta(seconds=10) <= begin.time < T0 + timedelta(seconds=10.5)

    inject(h, kind="stall", phase="begin", seconds=10)
    await h.execute("p", "e-2")
    await h.run_for(2)
    await h.cancel("e-2")
    await until(lambda: any(f.execution_id == "e-2" for f in h.finishes()))
    await h.run_for(10)
    assert len(h.recorder.of_type(events.TASK_BEGIN)) == 1  # e-2 never began
    (finish,) = [f for f in h.finishes() if f.execution_id == "e-2"]
    assert (finish.result, finish.message) == ("cancelled", "cancelled: bound reached")
    await h.stop()


async def test_fault_stall_advance_holds_the_first_task_advance() -> None:
    h = await started({"p": TWO_NOOPS})
    inject(h, kind="stall", phase="advance", seconds=20)
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(19.5)
    assert h.advances() == []
    assert len(h.uplinked()) == 1
    await h.run_for(0.75)
    await until(lambda: len(h.uplinked()) == 2)
    assert h.advances() == [1]
    h.ack()
    await settle()
    assert h.advances() == [1, 2]  # only the first is held
    assert h.finish().result == "pass"
    await h.stop()


async def test_fault_stall_finish_holds_task_finish_even_a_cancel_confirmation() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    inject(h, kind="stall", phase="finish", seconds=15)
    await h.execute("p", "e-1")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(14.5)
    assert h.finishes() == []
    await h.run_for(0.75)
    await until(lambda: bool(h.finishes()))
    assert h.finish().result == "pass"
    finished = h.recorder.of_type(events.TASK_FINISH)[0].time
    assert T0 + timedelta(seconds=15) <= finished < T0 + timedelta(seconds=15.5)

    inject(h, kind="stall", phase="finish", seconds=15)
    await h.execute("p", "e-2")
    await until(lambda: len(h.uplinked()) == 2)
    await h.cancel("e-2")
    await h.run_for(14.5)
    assert len(h.finishes()) == 1
    await h.run_for(0.75)
    await until(lambda: len(h.finishes()) == 2)
    assert h.finishes()[1].result == "cancelled"
    await h.stop()


async def test_fault_overrun_runs_longer_and_can_be_cancelled_meanwhile() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    inject(h, kind="overrun", seconds=30)
    await h.execute("p", "e-1")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await h.run_for(29.5)
    assert h.finishes() == []
    assert (await h.record("e-1"))["state"] == "running"
    await h.run_for(0.75)
    await until(lambda: bool(h.finishes()))
    assert (h.finish().result, h.finish().step) == ("pass", 1)

    inject(h, kind="overrun", seconds=30)
    await h.execute("p", "e-2")
    await until(lambda: len(h.uplinked()) == 2)
    h.ack()
    await h.run_for(5)
    await h.cancel("e-2")
    await until(lambda: len(h.finishes()) == 2)
    assert h.finishes()[1].result == "cancelled"
    await h.stop()


async def test_fault_ignore_cancel_lets_the_script_finish_with_its_real_result() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 20)")})
    inject(h, kind="ignore-cancel")
    await h.execute("p")
    await settle()
    await h.cancel(reason="first")
    await h.run_for(10)
    assert h.finishes() == []
    assert (await h.record())["state"] == "running"
    await h.cancel(reason="second")  # still ignored
    await h.run_for(10.25)
    finish = h.finish()
    assert (finish.result, finish.message) == ("fail", "condition not met within 20 s")
    assert h.runner.clear_faults() == 0
    await h.stop()


async def test_fault_clear_leaves_an_ignored_cancel_ignored() -> None:
    """D-22: ``clear`` only drops pending faults; an execution whose cancel was ignored
    still runs to its natural end and publishes its real task.finish then."""
    h = await started({"p": script("await ctx.wait_for('x == 1', 60)")})
    inject(h, kind="ignore-cancel")
    await h.execute("p")
    await settle()
    await h.cancel(reason="first")
    await h.run_for(10)
    assert h.runner.clear_faults() == 0
    await h.run_for(20)
    assert h.finishes() == []
    h.frame(x=1)
    await until(lambda: bool(h.finishes()))
    finish = h.finish()
    assert (finish.result, finish.step) == ("pass", 1)
    assert (await h.record())["state"] == "complete"
    await h.stop()


async def test_fault_clear_drops_the_pending_faults() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    inject(h, kind="fail-step", step=1, count=5)
    inject(h, kind="ignore-cancel")
    assert h.runner.clear_faults() == 2
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    h.ack()
    await settle()
    assert h.finish().result == "pass"
    await h.stop()


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "fail-step", "scid": "101", "procedure_id": "p", "step": 2},
        {"kind": "prompt", "scid": "101", "procedure_id": "p", "step": 1, "text": "Go?"},
        {"kind": "stall", "scid": "101", "procedure_id": "p", "phase": "finish", "seconds": 5},
        {"kind": "overrun", "scid": "101", "procedure_id": "p", "seconds": 0.5, "count": 3},
        {"kind": "ignore-cancel", "scid": "101", "procedure_id": "p"},
        {"kind": "clear"},
    ],
)
def test_faults_api_accepts(body: dict[str, Any]) -> None:
    app = create_app(offline_settings(SERVICE))
    with TestClient(app) as client:
        resp = client.post("/v1/faults", json=body)
        assert resp.status_code == 202, resp.text
        accepted = resp.json()
        assert accepted["kind"] == body["kind"]
        assert str(uuid.UUID(accepted["fault_id"])) == accepted["fault_id"]
        pending = app.state.runner.faults.pending
        assert len(pending) == (0 if body["kind"] == "clear" else 1)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kind": "no-such-kind", "scid": "101", "procedure_id": "p"},
        {"kind": "fail-step", "scid": "101", "procedure_id": "p"},
        {"kind": "fail-step", "scid": "101", "procedure_id": "p", "step": 0},
        {"kind": "fail-step", "scid": "bad id", "procedure_id": "p", "step": 1},
        {"kind": "fail-step", "scid": "101", "procedure_id": "p", "step": 1, "count": 0},
        {"kind": "fail-step", "scid": "101", "procedure_id": "p", "step": 1, "text": "x"},
        {"kind": "prompt", "scid": "101", "procedure_id": "p", "step": 1, "text": ""},
        {"kind": "prompt", "scid": "101", "procedure_id": "p", "step": 1, "text": "x" * 501},
        {"kind": "stall", "scid": "101", "procedure_id": "p", "phase": "end", "seconds": 5},
        {"kind": "stall", "scid": "101", "procedure_id": "p", "phase": "begin", "seconds": 0},
        {"kind": "overrun", "scid": "101", "seconds": 5},
        {"kind": "ignore-cancel", "scid": "101", "procedure_id": "p", "colour": "red"},
        {"kind": "clear", "scid": "101"},
        {"kind": "clear", "count": 2},
        {"kind": "prompt", "scid": "101", "procedure_id": "p", "step": 1, "text": "t", "count": 2},
    ],
)
def test_faults_api_rejects(body: dict[str, Any]) -> None:
    app = create_app(offline_settings(SERVICE))
    with TestClient(app) as client:
        resp = client.post("/v1/faults", json=body)
        assert resp.status_code == 422, resp.text
        assert resp.headers["content-type"] == "application/problem+json"
        assert app.state.runner.faults.pending == []


# ---- frames still on their way at a deadline (TC-51, TC-62)


async def test_a_frame_sampled_before_the_deadline_that_arrives_after_it_still_verifies() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 10)")})
    h.runner.frame_grace_real_s = 5.0
    await h.execute("p")
    await until(lambda: len(h.recorder.of_type(events.TASK_BEGIN)) == 1)
    sampled = h.clock.now() + timedelta(seconds=9.5)
    await h.run_for(9.75, frames=True)
    await h.run_for(0.5)  # past the deadline; the last frame arrived 0.5 s ago
    assert h.finishes() == []  # waiting for the frames in flight
    h.runner.on_frame(SCID, sampled, {"x": 1}, [])
    await until(lambda: len(h.finishes()) == 1)
    assert h.finish().result == "pass"
    await h.stop()


async def test_a_frame_sampled_after_the_deadline_ends_the_wait_without_verifying() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 10)")})
    h.runner.frame_grace_real_s = 5.0
    await h.execute("p")
    await until(lambda: len(h.recorder.of_type(events.TASK_BEGIN)) == 1)
    await h.run_for(9.75, frames=True)
    await h.run_for(0.5)
    assert h.finishes() == []
    h.frame(x=1)  # sampled after the deadline: it doesn't count, and nothing is in flight
    await until(lambda: len(h.finishes()) == 1)
    assert h.finish().message == "condition not met within 10 s"
    await h.stop()


async def test_without_frames_the_wait_fails_once_the_grace_has_passed() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 10)")})
    h.runner.frame_grace_real_s = 0.05
    await h.execute("p")
    await until(lambda: len(h.recorder.of_type(events.TASK_BEGIN)) == 1)
    await h.run_for(9.75, frames=True)
    await h.run_for(0.5)
    await until(lambda: len(h.finishes()) == 1)
    assert h.finish().message == "condition not met within 10 s"
    await h.stop()


async def test_an_ack_in_a_frame_sampled_before_the_deadline_still_verifies_the_send() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    h.runner.frame_grace_real_s = 5.0
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    sampled = h.clock.now() + timedelta(seconds=29.9)
    await h.run_for(29.75, frames=True)
    await h.run_for(0.5)
    assert h.finishes() == []
    command_id = h.uplinked()[-1].command_id
    h.runner.on_frame(SCID, sampled, {}, [CommandAck(command_id=command_id, result="accepted")])
    await until(lambda: len(h.finishes()) == 1)
    assert h.finish().result == "pass"
    await h.stop()


# D-45 (#52): no grace when the SCID's frames aren't flowing; at most 1.5 s simulated.


async def test_no_frame_grace_for_a_scid_whose_frames_never_came() -> None:
    h = await started({})
    h.runner.frame_grace_real_s = 5.0
    assert h.runner.frame_grace_s(SCID) == 0.0
    await h.stop()


async def test_no_frame_grace_once_the_frames_stopped_for_more_than_a_second() -> None:
    h = await started({})
    h.runner.frame_grace_real_s = 5.0
    h.frame()
    h.wall.advance(1.0)
    assert h.runner.frame_grace_s(SCID) == 1.5  # still flowing, capped at 1.5 s simulated
    h.wall.advance(0.25)
    assert h.runner.frame_grace_s(SCID) == 0.0
    assert h.runner.frame_grace_s("SC-OTHER") == 0.0  # per SCID
    await h.stop()


async def test_the_frame_grace_is_the_real_limit_when_that_is_shorter() -> None:
    h = await started({})
    h.runner.frame_grace_real_s = 0.3
    h.frame()
    assert h.runner.frame_grace_s(SCID) == 0.3  # 1x: 1.5 s simulated is 1.5 s real
    await h.stop()


async def test_at_10x_the_frame_grace_is_capped_at_1_5_s_simulated() -> None:
    h = await started({})
    h.runner.frame_grace_real_s = 0.3
    h.clock.set_anchor(h.clock.anchor.reanchor(h.wall.now(), speed=10))  # type: ignore[union-attr]
    h.frame()
    assert h.runner.frame_grace_s(SCID) == pytest.approx(0.15)
    await h.stop()


async def test_a_wait_without_frames_fails_at_its_deadline_without_a_grace() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 10)")})
    h.runner.frame_grace_real_s = 5.0
    await h.execute("p")
    await until(lambda: len(h.recorder.of_type(events.TASK_BEGIN)) == 1)
    await h.run_for(10.25)  # no frames: the transmitter is off
    await until(lambda: len(h.finishes()) == 1, seconds=1)
    assert h.finish().message == "condition not met within 10 s"
    await h.stop()


async def test_a_send_without_frames_is_not_verified_at_its_timeout_without_a_grace() -> None:
    h = await started({"p": script("await ctx.send('NOOP')")})
    h.runner.frame_grace_real_s = 5.0
    await h.execute("p")
    await until(lambda: len(h.uplinked()) == 1)
    await h.run_for(30.25)
    await until(lambda: len(h.finishes()) == 1, seconds=1)
    assert h.finish().result == "fail"
    await h.stop()


async def test_at_10x_a_wait_with_frames_in_flight_ends_within_1_5_s_simulated() -> None:
    h = await started({"p": script("await ctx.wait_for('x == 1', 10)")})
    h.runner.frame_grace_real_s = 5.0
    h.clock.set_anchor(h.clock.anchor.reanchor(h.wall.now(), speed=10))  # type: ignore[union-attr]
    await h.execute("p")
    await until(lambda: len(h.recorder.of_type(events.TASK_BEGIN)) == 1)
    await h.run_for(0.75, frames=True)  # 7.5 s simulated
    await h.run_for(0.5)  # past the deadline; the frames are still flowing
    began = asyncio.get_running_loop().time()
    await until(lambda: len(h.finishes()) == 1, seconds=2)
    assert asyncio.get_running_loop().time() - began < 1.0  # 0.15 s real, not 5 s
    assert h.finish().message == "condition not met within 10 s"
    await h.stop()
