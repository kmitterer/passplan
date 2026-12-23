"""The fleet: telecommands from Kafka, frames on time, Redis state and the API (design.md §6.4)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import CloudEvent, Telecommand, TelemetryFrame, events
from fastapi.testclient import TestClient
from service_kit.fakes import FakeRedis, Recorder
from service_kit.redis_keys import Spacecraft
from service_kit.testing import offline_settings
from simclock import Anchor, ManualWallClock, SimClock
from spacecraft.fleet import MAX_COMMITS, Fleet, UnknownVehicleError
from spacecraft.main import SERVICE, create_app
from spacecraft.scenario import load_scids

REPO = Path(__file__).resolve().parents[4]
T0 = datetime(2027, 1, 4, 0, 10, tzinfo=UTC)
WALL = datetime(2026, 12, 21, 12, tzinfo=UTC)
TOPIC = "ground.space-uplink.v1"


def clock_at(sim: datetime, speed: float = 10) -> tuple[SimClock, ManualWallClock]:
    wall = ManualWallClock(WALL)
    clock = SimClock(wall)
    clock.set_anchor(Anchor(sim, WALL, speed, False, 1))
    return clock, wall


def make_fleet(clock: SimClock, redis: FakeRedis, recorder: Recorder) -> Fleet:
    return Fleet(
        clock,
        recorder,
        redis,  # type: ignore[arg-type]
        content_dir=REPO / "content",
        scenario_name="default",
    )


def uplink(command: str, command_id: str, scid: str = "101", **params: Any) -> CloudEvent:
    return CloudEvent.build(
        type=events.TELECOMMAND_FORWARD,
        source="ground",
        time=T0,
        subject=scid,
        data=Telecommand(
            scid=scid, command_id=command_id, command=command, params=params, execution_id="e-1"
        ),
    )


def record(offset: int) -> SimpleNamespace:
    return SimpleNamespace(topic=TOPIC, partition=0, offset=offset)


def frames(recorder: Recorder) -> list[tuple[datetime, TelemetryFrame]]:
    return [
        (event.time, event.data_as(TelemetryFrame))
        for event in recorder.of_type(events.TELEMETRY_SEND)
    ]


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def until(condition: Callable[[], bool], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


def test_scenario_scids() -> None:
    assert load_scids(REPO / "content", "default") == [str(n) for n in range(101, 113)]
    with pytest.raises(ValueError, match="invalid scenario name"):
        load_scids(REPO / "content", "../x")
    with pytest.raises(ValueError, match="not readable"):
        load_scids(REPO / "content", "missing")


async def test_new_vehicles_are_created_and_saved() -> None:
    clock, _ = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101", "102"])
    assert fleet.loaded.is_set()
    assert set(redis.hashes) == {Spacecraft.vehicle("101"), Spacecraft.vehicle("102")}
    assert recorder.sent == []


async def test_telecommand_effect_frames_and_offset(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    runner = asyncio.create_task(fleet.run())
    try:
        await fleet.handle(uplink("TX_ON", "c-1"), record(41))
        assert redis.strings[Spacecraft.offset(TOPIC, 0)] == "41"
        assert recorder.sent == []  # transmitter still off
        await settle()
        wall.advance(0.5)  # 5 s simulated: tx on, first frame with the ack
        await until(lambda: len(frames(recorder)) == 1)
        time, frame = frames(recorder)[0]
        assert time == T0 + timedelta(seconds=5)
        assert frame.values["tx_state"] == "on"
        assert [(a.command_id, a.result) for a in frame.acks] == [("c-1", "accepted")]
        topic, key, _ = recorder.sent[0]
        assert (topic, key) == ("spacecraft.space-downlink.v1", "101")

        wall.advance(0.2)  # 2 s simulated: the next frame
        await until(lambda: len(frames(recorder)) == 2)
        await fleet.handle(uplink("BOGUS", "c-2"), record(42))
        _, last = frames(recorder)[-1]
        assert [(a.command_id, a.reason) for a in last.acks] == [("c-2", "unknown-command")]
        rejected = [
            r for r in caplog.records if getattr(r, "event.action", "") == "command-rejected"
        ]
        assert [getattr(r, "event.reason") for r in rejected] == ["unknown-command"]
    finally:
        runner.cancel()


async def test_a_telecommand_takes_effect_from_when_ground_sent_it() -> None:
    """TC-51, TC-62: a late delivery (real time, more simulated time at a higher speed)
    doesn't move the command's effect."""
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    wall.advance(0.3)  # 3 s simulated in flight
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))  # sent at T0
    vehicle = fleet.vehicles["101"]
    assert vehicle.effects["TX_ON"].due == T0 + timedelta(seconds=5)


async def test_unknown_scid_and_other_events_only_move_the_offset() -> None:
    clock, _ = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    before = dict(redis.hashes)
    await fleet.handle(uplink("NOOP", "c-1", scid="999"), record(5))
    other = uplink("NOOP", "c-2").model_copy(update={"type": events.TELECOMMAND_SEND})
    await fleet.handle(other, record(6))
    bad = uplink("NOOP", "c-3").model_copy(update={"data": {"scid": "101"}})
    await fleet.handle(bad, record(7))
    assert redis.strings[Spacecraft.offset(TOPIC, 0)] == "7"
    assert redis.hashes == before


async def test_restart_carries_on_without_old_frames() -> None:
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))
    await fleet.handle(uplink("SET_HEATER", "c-2", state="on"), record(2))

    wall.advance(60)  # 600 s simulated later, a new process
    restarted = Recorder()
    again = make_fleet(clock, redis, restarted)
    await again.load(["101"])
    sent = frames(restarted)
    assert [time for time, _ in sent] == [clock.now()]
    assert sent[0][1].values["tx_state"] == "on"
    assert sent[0][1].values["heater_state"] == "on"
    assert sent[0][1].values["command_count"] == 2


async def test_publish_is_retried() -> None:
    clock, _ = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))
    clock.set_anchor(Anchor(T0 + timedelta(seconds=5), WALL, 10, False, 2))
    recorder.fail = 1
    await fleet.tick()
    assert len(frames(recorder)) == 1


async def test_a_tick_sends_every_frame_in_one_batch_and_saves_in_one_pipeline() -> None:
    clock, wall = clock_at(T0, speed=10)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    scids = load_scids(REPO / "content", "default")
    await fleet.load(scids)
    for offset, scid in enumerate(scids):
        await fleet.handle(uplink("TX_ON", f"c-{scid}", scid=scid), record(offset))
    wall.advance(0.5)  # every transmitter on: a frame due for each of the twelve
    await fleet.flush()
    recorder.batches.clear()
    pipelines = redis.pipelines
    await fleet.tick()
    await fleet.flush()
    assert recorder.batches == [12]
    assert redis.pipelines == pipelines + 1
    assert sorted(key for _, key, _ in recorder.sent) == sorted(scids)
    wall.advance(0.4)  # two more frame periods: every vehicle's frames, in order
    recorder.sent.clear()
    await fleet.tick()
    await fleet.flush()
    assert recorder.batches[-1] == 24
    for scid in scids:
        times = [event.time for _, key, event in recorder.sent if key == scid]
        assert times == [T0 + timedelta(seconds=7), T0 + timedelta(seconds=9)]
    assert redis.pipelines == pipelines + 2
    assert all(not vehicle.changed for vehicle in fleet.vehicles.values())


async def test_a_tick_does_not_wait_for_acks_and_saves_only_after_them() -> None:
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101", "102"])
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))
    await fleet.handle(uplink("TX_ON", "c-2", scid="102"), record(2))
    wall.advance(0.5)
    acks: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    recorder.hold = acks
    pipelines = redis.pipelines
    await asyncio.wait_for(fleet.tick(), 1)  # returns with the acks outstanding
    assert len(frames(recorder)) == 2
    wall.advance(0.2)
    await asyncio.wait_for(fleet.tick(), 1)  # the next frames are not held up either
    assert len(frames(recorder)) == 4
    await settle()
    assert redis.pipelines == pipelines  # nothing saved before the acknowledgements
    acks.set_result(None)
    await fleet.flush()
    assert redis.pipelines == pipelines + 2
    stored = json.loads(redis.hashes[Spacecraft.vehicle("101")]["next_frame_at"])
    assert stored == "2027-01-04T00:10:09.000Z"


async def test_ticks_wait_once_too_many_commits_are_outstanding() -> None:
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))
    wall.advance(0.3)  # the first frame (T0 + 5 s) is due at the first tick
    acks: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    recorder.hold = acks
    for _ in range(MAX_COMMITS):
        wall.advance(0.2)
        await asyncio.wait_for(fleet.tick(), 1)
    wall.advance(0.2)
    blocked = asyncio.create_task(fleet.tick())
    await settle()
    assert not blocked.done()  # the broker is not acknowledging: stop piling up ticks
    acks.set_result(None)
    await asyncio.wait_for(blocked, 1)


async def test_a_failed_batch_is_sent_again_before_saving() -> None:
    clock, wall = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101"])
    await fleet.handle(uplink("TX_ON", "c-1"), record(1))
    wall.advance(0.5)
    failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    failed.set_exception(ConnectionError("broker gone"))
    recorder.hold = failed
    await fleet.tick()
    recorder.hold = None
    await fleet.flush()
    assert [time for time, _ in frames(recorder)] == [T0 + timedelta(seconds=5)] * 2


async def test_reject_command_fault_rejects_the_next_commands_of_that_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    clock, _ = clock_at(T0)
    redis, recorder = FakeRedis(), Recorder()
    fleet = make_fleet(clock, redis, recorder)
    await fleet.load(["101", "102"])
    fault_id = fleet.reject_command("101", "SET_HEATER", "heater busy", count=2)
    with pytest.raises(UnknownVehicleError):
        fleet.reject_command("999", "NOOP", "x")
    commands = [
        ("102", "SET_HEATER", {"state": "on"}),  # another spacecraft
        ("101", "NOOP", {}),  # another command
        ("101", "SET_HEATER", {"state": "on"}),
        ("101", "SET_HEATER", {"state": "on"}),
        ("101", "SET_HEATER", {"state": "on"}),  # count used up
    ]
    for offset, (scid, name, params) in enumerate(commands, start=1):
        await fleet.handle(uplink(name, f"c-{offset}", scid, **params), record(offset))
    acks = {
        ack.command_id: (ack.result, ack.reason)
        for vehicle in fleet.vehicles.values()
        for ack in vehicle.acks
    }
    assert acks == {
        "c-1": ("accepted", None),
        "c-2": ("accepted", None),
        "c-3": ("rejected", "heater busy"),
        "c-4": ("rejected", "heater busy"),
        "c-5": ("accepted", None),
    }
    assert fleet.vehicles["101"].values["command_count"] == 2
    assert fleet.rejections == []
    applied = [r for r in caplog.records if getattr(r, "event.action", "") == "fault-applied"]
    assert [r.details["fault_id"] for r in applied] == [fault_id, fault_id]
    rejected = [r for r in caplog.records if getattr(r, "event.action", "") == "command-rejected"]
    # #47: a code in event.reason, the fault's free text in details
    assert [getattr(r, "event.reason") for r in rejected] == ["command-rejected"] * 2
    assert [r.details["reason"] for r in rejected] == ["heater busy"] * 2  # type: ignore[attr-defined]


async def test_clear_drops_the_pending_rejections() -> None:
    clock, _ = clock_at(T0)
    fleet = make_fleet(clock, FakeRedis(), Recorder())
    await fleet.load(["101"])
    fleet.reject_command("101", "NOOP", "no")
    fleet.reject_command("101", "TX_ON", "no", count=3)
    assert fleet.clear_faults() == 2
    await fleet.handle(uplink("NOOP", "c-1"), record(1))
    assert [a.result for a in fleet.vehicles["101"].acks] == ["accepted"]


class TestApi:
    def make(self) -> tuple[TestClient, Fleet, SimClock]:
        app = create_app(offline_settings(SERVICE), content_dir=REPO / "content")
        clock: SimClock = app.state.runtime.clock
        fleet = make_fleet(clock, FakeRedis(), Recorder())
        app.state.fleet = fleet
        return TestClient(app), fleet, clock

    def test_not_ready_then_values(self) -> None:
        client, fleet, clock = self.make()
        with client:
            assert client.get("/v1/spacecraft").status_code == 503
            clock.set_anchor(Anchor(T0, clock.wall.now(), 10, True, 1))
            assert client.get("/v1/spacecraft/101").json()["type"].endswith("vehicles-not-ready")
            client.portal.call(fleet.load, ["101", "102"])  # type: ignore[union-attr]

            listed = client.get("/v1/spacecraft").json()
            assert [v["scid"] for v in listed["spacecraft"]] == ["101", "102"]
            one = client.get("/v1/spacecraft/101").json()
            assert one["values"]["battery_soc"] == 80
            assert client.get("/v1/spacecraft/999").status_code == 404

    def test_set_telemetry_fault(self) -> None:
        client, fleet, clock = self.make()
        with client:
            clock.set_anchor(Anchor(T0, clock.wall.now(), 10, True, 1))
            client.portal.call(fleet.load, ["101"])  # type: ignore[union-attr]
            body = {"kind": "set-telemetry", "scid": "101", "values": {"battery_soc": 5}}
            answer = client.post("/v1/faults", json=body)
            assert answer.status_code == 200
            assert answer.json()["values"]["battery_soc"] == 5
            assert client.get("/v1/spacecraft/101").json()["values"]["battery_soc"] == 5
            # BD-107: the reported schedule_version, so a load can be uploaded but not active
            older = {**body, "values": {"schedule_version": 0}}
            assert client.post("/v1/faults", json=older).json()["values"]["schedule_version"] == 0

            for bad, status in [
                ({**body, "values": {"schedule_version": -1}}, 422),
                ({**body, "values": {"schedule_version": 1.5}}, 422),
                ({**body, "values": {"schedule_version": "2"}}, 422),
                ({**body, "kind": "no-link"}, 422),
                ({**body, "values": {}}, 422),
                ({**body, "values": {"tx_state": "on"}}, 422),
                ({**body, "values": {"battery_soc": 101}}, 422),
                ({**body, "scid": "999"}, 404),
            ]:
                assert client.post("/v1/faults", json=bad).status_code == status, bad

    def test_reject_command_and_clear_faults(self) -> None:
        client, fleet, clock = self.make()
        with client:
            body = {"kind": "reject-command", "scid": "101", "command": "TX_ON", "reason": "no"}
            assert client.post("/v1/faults", json=body).status_code == 503
            clock.set_anchor(Anchor(T0, clock.wall.now(), 10, True, 1))
            client.portal.call(fleet.load, ["101"])  # type: ignore[union-attr]
            answer = client.post("/v1/faults", json={**body, "count": 2})
            assert answer.status_code == 202
            accepted = answer.json()
            assert accepted["kind"] == "reject-command"
            assert str(uuid.UUID(accepted["fault_id"])) == accepted["fault_id"]
            (rejection,) = fleet.rejections
            assert (rejection.command, rejection.reason, rejection.remaining) == ("TX_ON", "no", 2)

            cleared = client.post("/v1/faults", json={"kind": "clear"})
            assert cleared.status_code == 202
            assert cleared.json()["kind"] == "clear"
            assert fleet.rejections == []

            for bad, status in [
                ({**body, "scid": "999"}, 404),
                ({**body, "command": "tx_on"}, 422),
                ({**body, "command": "A" * 33}, 422),
                ({**body, "reason": ""}, 422),
                ({**body, "reason": "x" * 65}, 422),
                ({**body, "count": 0}, 422),
                ({k: v for k, v in body.items() if k != "reason"}, 422),
                ({**body, "values": {"battery_soc": 5}}, 422),
                (
                    {
                        "kind": "set-telemetry",
                        "scid": "101",
                        "values": {"battery_soc": 5},
                        "count": 2,
                    },
                    422,
                ),
                ({"kind": "clear", "scid": "101"}, 422),
                ({"kind": "late-aos"}, 422),
            ]:
                answer = client.post("/v1/faults", json=bad)
                assert answer.status_code == status, bad
                assert answer.headers["content-type"] == "application/problem+json"
            assert fleet.rejections == []
