"""The planner on simulated time, restarts and outcomes (design.md §6.1, REQ-705, BD-83)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import (
    ActivityAdd,
    ActivityComplete,
    ActivityRemove,
    CloudEvent,
    ContactRequest,
    events,
)
from mission_planning.outcomes import OutcomeHandler, outcome_consumer
from mission_planning.planner import Planner
from mission_planning.state import PlanningState
from simclock import Anchor, ManualWallClock, SimClock

REPO = Path(__file__).resolve().parents[4]
T0 = datetime(2027, 1, 4, tzinfo=UTC)
WALL = datetime(2026, 12, 21, 12, tzinfo=UTC)
REMOVALS = "passplan-administrator.activity.v1"


class FakeRedis:
    """The few Redis commands the state uses, in memory."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, name: str) -> str | None:
        return self.strings.get(name)

    async def set(self, name: str, value: str) -> bool:
        self.strings[name] = value
        return True

    async def sismember(self, name: str, value: str) -> int:
        return int(value in self.sets.get(name, set()))

    async def sadd(self, name: str, *values: str) -> int:
        self.sets.setdefault(name, set()).update(values)
        return len(values)

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._ops: list[Any] = []

    async def __aenter__(self) -> FakePipeline:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def hset(self, name: str, key: str, value: str) -> None:
        self._ops.append(lambda: self._redis.hashes.setdefault(name, {}).__setitem__(key, value))

    def set(self, name: str, value: str) -> None:
        self._ops.append(lambda: self._redis.strings.__setitem__(name, value))

    async def execute(self) -> None:
        for op in self._ops:
            op()


class Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, CloudEvent]] = []
        self.fail = 0

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        if self.fail:
            self.fail -= 1
            raise ConnectionError("kafka down")
        self.sent.append((topic, key, event))

    def types(self) -> list[str]:
        return [event.type for _, _, event in self.sent]


def clock_at(sim: datetime) -> tuple[SimClock, ManualWallClock]:
    wall = ManualWallClock(WALL)
    clock = SimClock(wall)
    clock.set_anchor(
        Anchor(sim_epoch=sim, wall_anchor=WALL, speed=30, paused=False, clock_version=1)
    )
    return clock, wall


def make_planner(clock: SimClock, redis: FakeRedis, recorder: Recorder, loads: Path) -> Planner:
    planner = Planner(
        clock,
        recorder,
        PlanningState(redis),  # type: ignore[arg-type]
        content_dir=REPO / "content",
        scenario_name="default",
        loads_dir=loads,
    )
    planner.load()
    return planner


async def until(condition: Callable[[], bool], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


async def run_until(planner: Planner, steps: int) -> None:
    await planner.start()
    try:
        await until(lambda: not (planner.steps_done < steps), 10)
    finally:
        await planner.stop()


@pytest.mark.req("REQ-703")
async def test_start_then_noon_publishes_schedules_loads_and_spc_load(tmp_path: Path) -> None:
    clock, _ = clock_at(T0 + timedelta(hours=12, seconds=1))
    redis, recorder = FakeRedis(), Recorder()
    planner = make_planner(clock, redis, recorder, tmp_path)
    await run_until(planner, 2)

    schedules = [e for _, _, e in recorder.sent if e.type == events.CONTACT_SCHEDULE_UPDATE]
    adds = [e for _, _, e in recorder.sent if e.type == events.ACTIVITY_ADD]
    assert len(schedules) == 24  # 12 at the start, 12 at noon
    assert len(adds) == 12
    first = schedules[0].data
    assert first["schedule_version"] == 1
    assert first["horizon"] == {
        "start": "2027-01-04T00:00:00.000Z",
        "end": "2027-01-05T00:00:00.000Z",
    }
    noon = [e.data for e in schedules if e.data["schedule_version"] == 2]
    assert {d["scid"] for d in noon} == {str(n) for n in range(101, 113)}
    assert noon[0]["horizon"]["end"] == "2027-01-06T00:00:00.000Z"

    add = adds[0].data_as(ActivityAdd)
    assert add.activity_id == f"spc-load-{add.scid}-2027-01-05"
    path = Path(str(add.arguments["loadfile"]))
    assert path == tmp_path / add.scid / "2027-01-05.json"
    load = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    assert load["schedule_version"] == 2
    assert load["load_date"] == "2027-01-05"
    assert all(c["aos"].startswith("2027-01-05") for c in load["contacts"])
    assert set(load) == {"scid", "load_date", "schedule_version", "contacts"}
    for topic, key, event in recorder.sent:
        assert key == event.data["scid"]
        assert topic == events.EVENT_TOPICS[event.type]
        assert event.time == clock.now()


@pytest.mark.req("REQ-705")
async def test_a_restart_does_not_publish_the_current_cycle_again(tmp_path: Path) -> None:
    clock, _ = clock_at(T0 + timedelta(hours=12, seconds=1))
    redis, first = FakeRedis(), Recorder()
    await run_until(make_planner(clock, redis, first, tmp_path), 2)
    again = Recorder()
    await run_until(make_planner(clock, redis, again, tmp_path), 2)
    assert again.sent == []


@pytest.mark.req("REQ-705")
async def test_a_restart_finishes_a_half_done_step(tmp_path: Path) -> None:
    clock, _ = clock_at(T0 + timedelta(hours=12, seconds=1))
    redis, first = FakeRedis(), Recorder()
    planner = make_planner(clock, redis, first, tmp_path)
    assert planner.plan is not None
    await planner.run_step(planner.plan.steps[0])
    # Half the noon step: spacecraft 101 only.
    noon = planner.plan.steps[1]
    await planner._schedule(noon, "101")  # type: ignore[arg-type]
    again = Recorder()
    await run_until(make_planner(clock, redis, again, tmp_path), 2)
    assert len(again.sent) == 22  # 11 schedules and 11 spc-loads
    assert "101" not in {key for _, key, _ in again.sent}


async def test_publishing_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("service_kit.backoff.backoff_delays", lambda: iter([0.0] * 10))
    clock, _ = clock_at(T0 + timedelta(seconds=1))
    recorder = Recorder()
    recorder.fail = 2
    await run_until(make_planner(clock, FakeRedis(), recorder, tmp_path), 1)
    assert len(recorder.sent) == 12


async def test_the_next_step_waits_for_its_simulated_time(tmp_path: Path) -> None:
    clock, wall = clock_at(T0 + timedelta(hours=11, minutes=59))
    recorder = Recorder()
    planner = make_planner(clock, FakeRedis(), recorder, tmp_path)
    await planner.start()
    try:
        await until(lambda: not (planner.steps_done < 1), 5)
        await asyncio.sleep(0.05)
        assert recorder.types().count(events.ACTIVITY_ADD) == 0
        wall.advance(3)  # 90 s simulated at 30x
        await until(lambda: not (planner.steps_done < 2), 5)
        assert recorder.types().count(events.ACTIVITY_ADD) == 12
    finally:
        await planner.stop()


# ---------------------------------------------------------------------- outcomes


def record(offset: int, topic: str = "passplan.activity.v1") -> SimpleNamespace:
    return SimpleNamespace(topic=topic, partition=1, offset=offset)


@pytest.mark.req("REQ-705")
async def test_outcomes_of_issued_activities_are_recorded_with_the_offset() -> None:
    redis = FakeRedis()
    state = PlanningState(redis)  # type: ignore[arg-type]
    await state.record_issued("101", "spc-load-101-2027-01-05")
    handler = OutcomeHandler(state)
    complete = CloudEvent.build(
        type=events.ACTIVITY_COMPLETE,
        source="passplan-executive",
        time=T0,
        data=ActivityComplete(
            scid="101",
            activity_id="spc-load-101-2027-01-05",
            procedure_id="spc-load",
            contact_id="c-0123456789abcdef",
            task_id="t-1",
        ),
    )
    foreign = CloudEvent.build(
        type=events.ACTIVITY_REMOVE,
        source="passplan-administrator",
        time=T0,
        data=ActivityRemove(scid="101", activity_id="op-1", procedure_id="p", actor="alice"),
    )
    await handler(complete, record(41))
    await handler(foreign, record(42, REMOVALS))
    outcomes = redis.hashes["mission-planning:spacecraft:101:outcomes"]
    assert set(outcomes) == {"spc-load-101-2027-01-05"}
    assert json.loads(outcomes["spc-load-101-2027-01-05"])["outcome"] == "completed"
    assert redis.strings["mission-planning:offset:passplan.activity.v1:1"] == "41"
    assert await state.next_offsets("passplan.activity.v1", [0, 1]) == {1: 42}
    assert redis.strings[f"mission-planning:offset:{REMOVALS}:1"] == "42"
    assert await state.next_offsets(REMOVALS, [0, 1]) == {1: 43}


@pytest.mark.req("REQ-105")
async def test_a_removal_of_an_issued_activity_arrives_on_the_administrator_topic() -> None:
    """BD-103: ``activity.remove`` has its own topic, which the outcome consumer reads."""
    assert events.EVENT_TOPICS[events.ACTIVITY_REMOVE] == REMOVALS
    consumer = outcome_consumer("kafka:9092", "mission-planning", PlanningState(FakeRedis()))  # type: ignore[arg-type]
    assert REMOVALS in consumer.topics
    redis = FakeRedis()
    state = PlanningState(redis)  # type: ignore[arg-type]
    await state.record_issued("101", "spc-load-101-2027-01-05")
    removed = CloudEvent.build(
        type=events.ACTIVITY_REMOVE,
        source="passplan-administrator",
        time=T0,
        data=ActivityRemove(
            scid="101",
            activity_id="spc-load-101-2027-01-05",
            procedure_id="spc-load",
            actor="alice",
        ),
    )
    await OutcomeHandler(state)(removed, record(7, REMOVALS))
    outcome = redis.hashes["mission-planning:spacecraft:101:outcomes"]["spc-load-101-2027-01-05"]
    assert json.loads(outcome)["outcome"] == "removed"


@pytest.mark.req("REQ-045")
async def test_a_contact_request_is_logged_and_its_offset_saved(
    caplog: pytest.LogCaptureFixture,
) -> None:
    redis = FakeRedis()
    handler = OutcomeHandler(PlanningState(redis))  # type: ignore[arg-type]
    request = CloudEvent.build(
        type=events.CONTACT_REQUEST,
        source="passplan-executive",
        time=T0,
        data=ContactRequest(
            scid="101",
            reason="spc-load L1 is listed and no contact is left",
            window_start=T0,
            window_end=T0 + timedelta(hours=5),
        ),
    )
    record = SimpleNamespace(topic="passplan.contact-request.v1", partition=0, offset=7)
    with caplog.at_level("WARNING"):
        await handler(request, record)
    logged = [r for r in caplog.records if r.message == "Contact request received"]
    assert [getattr(r, "event.action") for r in logged] == ["contact-request-received"]
    # issue #42: event.reason is a code; the request's free-text reason is in details
    assert getattr(logged[0], "event.reason") == "not-planned"
    assert logged[0].details["reason"] == "spc-load L1 is listed and no contact is left"
    assert redis.strings["mission-planning:offset:passplan.contact-request.v1:0"] == "7"
    assert redis.hashes == {}
