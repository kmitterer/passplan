"""Links, signals and the RF gate (design.md §6.5)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import (
    CloudEvent,
    ContactScheduleUpdate,
    ContactSignal,
    DownlinkFrame,
    Telecommand,
    TelemetryFrame,
    events,
)
from fastapi.testclient import TestClient
from ground.links import LinkFault, LinkFaultKind, Links
from ground.main import SERVICE, create_app
from ground.station import Station
from service_kit.fakes import FakeRedis, Recorder
from service_kit.redis_keys import Ground
from service_kit.testing import offline_settings
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2027, 1, 4, 1, 0, tzinfo=UTC)
WALL = datetime(2026, 12, 21, 12, tzinfo=UTC)
PARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def contact(contact_id: str, aos: float, los: float, antenna: str = "SVB-1") -> dict[str, Any]:
    return {
        "contact_id": contact_id,
        "antenna": antenna,
        "aos": at(aos),
        "los": at(los),
        "contact_type": "nominal",
    }


def schedule(version: int, *contacts: dict[str, Any], scid: str = "101") -> ContactScheduleUpdate:
    return ContactScheduleUpdate.model_validate(
        {
            "scid": scid,
            "schedule_version": version,
            "horizon": {"start": T0, "end": at(86400)},
            "contacts": list(contacts),
        }
    )


def clock_at(sim: datetime, speed: float = 10) -> tuple[SimClock, ManualWallClock]:
    wall = ManualWallClock(WALL)
    clock = SimClock(wall)
    clock.set_anchor(Anchor(sim, WALL, speed, False, 1))
    return clock, wall


def record(topic: str, offset: int) -> SimpleNamespace:
    return SimpleNamespace(topic=topic, partition=0, offset=offset)


def schedule_event(update: ContactScheduleUpdate) -> CloudEvent:
    return CloudEvent.build(
        type=events.CONTACT_SCHEDULE_UPDATE,
        source="mission-planning",
        time=T0,
        subject=update.scid,
        data=update,
    )


def uplink(time: datetime, scid: str = "101") -> CloudEvent:
    return CloudEvent.build(
        type=events.TELECOMMAND_SEND,
        source="command-control",
        time=time,
        subject=scid,
        data=Telecommand(
            scid=scid,
            command_id="c-1",
            command="SET_HEATER",
            params={"state": "on"},
            execution_id="e-1",
        ),
        traceparent=PARENT,
    )


def downlink(time: datetime, scid: str = "101") -> CloudEvent:
    return CloudEvent.build(
        type=events.TELEMETRY_SEND,
        source="spacecraft",
        time=time,
        subject=scid,
        data=TelemetryFrame(scid=scid, frame_seq=3, values={"tx_state": "on"}),
    )


async def until(condition: Callable[[], bool], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


class TestLinks:
    def test_link_is_up_in_aos_inclusive_los_exclusive(self) -> None:
        links = Links()
        links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(0))
        assert links.link("101", at(99.999)) is None
        assert links.link("101", at(100)) is not None
        assert links.link("101", at(699.999)) is not None
        assert links.link("101", at(700)) is None
        assert links.link("102", at(300)) is None

    def test_a_newer_snapshot_replaces_an_older_one_is_ignored(self) -> None:
        links = Links()
        assert links.apply(schedule(2, contact("c-0000000000000001", 100, 700)), at(0))
        assert not links.apply(schedule(1, contact("c-0000000000000000", 0, 900)), at(0))
        assert links.link("101", at(50)) is None
        assert links.apply(schedule(3), at(0))
        assert links.link("101", at(300)) is None

    def test_acquire_at_aos_lose_at_los_never_twice(self) -> None:
        links = Links()
        links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(0))
        assert links.signals(at(50)) == []
        assert links.next_due(at(50)) == at(100)
        acquired = links.signals(at(100.2))  # a moment after AOS: still carries the AOS
        assert [(s.kind, s.record.acquired_at) for s in acquired] == [("acquire", at(100))]
        assert links.signals(at(200)) == []
        assert links.next_due(at(200)) == at(700)
        lost = links.signals(at(700.3))
        assert [(s.kind, s.record.lost_at) for s in lost] == [("lose", at(700))]
        assert links.signals(at(701)) == []
        assert links.next_due(at(701)) is None

    def test_a_contact_learned_after_aos_is_acquired_at_once(self) -> None:
        links = Links()
        links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(250))
        signals = links.signals(at(300))
        assert [(s.kind, s.record.acquired_at) for s in signals] == [("acquire", at(250))]

    def test_a_contact_learned_after_los_is_never_acquired(self) -> None:
        links = Links()
        links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(0))
        assert links.signals(at(800)) == []

    def test_a_contact_dropped_while_acquired_is_lost_at_once(self) -> None:
        links = Links()
        links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(0))
        links.signals(at(100))
        links.apply(schedule(2), at(150))
        lost = links.signals(at(200))
        assert [(s.kind, s.record.lost_at) for s in lost] == [("lose", at(150))]
        links.apply(
            schedule(3, contact("c-0000000000000001", 100, 700)), at(250)
        )  # back: not re-acquired
        assert links.signals(at(300)) == []

    def test_back_to_back_contacts(self) -> None:
        links = Links()
        links.apply(
            schedule(
                1,
                contact("c-0000000000000001", 100, 700),
                contact("c-0000000000000002", 700, 900, "SVB-2"),
            ),
            at(0),
        )
        links.signals(at(100))
        signals = links.signals(at(700))
        assert [(s.kind, s.record.contact_id) for s in signals] == [
            ("lose", "c-0000000000000001"),
            ("acquire", "c-0000000000000002"),
        ]


class TestStation:
    async def test_signals_on_time_and_saved_before_published(self) -> None:
        clock, wall = clock_at(at(90))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        await station.handle_schedule(
            schedule_event(schedule(1, contact("c-0000000000000001", 100, 700))),
            record("mission-planning.contact-schedule.v1", 4),
        )
        assert redis.strings[Ground.offset("mission-planning.contact-schedule.v1", 0)] == "4"
        assert "101" in redis.hashes[Ground.SCHEDULES]
        runner = asyncio.create_task(station.run())
        try:
            wall.advance(1)  # AOS
            await until(lambda: len(recorder.sent) == 1)
            topic, key, event = recorder.sent[0]
            assert (topic, key, event.type) == (
                "ground.contact-status.v1",
                "101",
                events.SIGNAL_ACQUIRE,
            )
            signal = event.data_as(ContactSignal)
            assert (signal.contact_id, signal.antenna) == ("c-0000000000000001", "SVB-1")
            assert signal.time == event.time
            assert redis.sets[Ground.CONTACTS_ACQUIRED] == {"c-0000000000000001"}
            assert redis.hashes[Ground.contact("c-0000000000000001")]["lost_at"] == "null"

            wall.advance(60)  # LOS
            await until(lambda: len(recorder.sent) == 2)
            assert recorder.sent[1][2].type == events.SIGNAL_LOSE
            assert redis.sets[Ground.CONTACTS_ACQUIRED] == set()
            assert redis.ttls[Ground.contact("c-0000000000000001")] == 3600
        finally:
            runner.cancel()

    async def test_no_signal_twice_across_a_restart(self) -> None:
        clock, wall = clock_at(at(100))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        await station.handle_schedule(
            schedule_event(schedule(1, contact("c-0000000000000001", 100, 700))),
            record("mission-planning.contact-schedule.v1", 0),
        )
        await station.tick()
        assert recorder.types() == [events.SIGNAL_ACQUIRE]

        again = Recorder()
        restarted = Station(clock, again, redis)  # type: ignore[arg-type]
        await restarted.load()
        await restarted.tick()
        assert again.sent == []
        wall.advance(60)
        await restarted.tick()
        assert again.types() == [events.SIGNAL_LOSE]

        third = Recorder()
        once_more = Station(clock, third, redis)  # type: ignore[arg-type]
        await once_more.load()
        await once_more.tick()
        assert third.sent == []

    async def test_a_lose_after_a_restart_when_the_contact_ended_meanwhile(self) -> None:
        clock, wall = clock_at(at(100))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        await station.handle_schedule(
            schedule_event(schedule(1, contact("c-0000000000000001", 100, 700))),
            record("mission-planning.contact-schedule.v1", 0),
        )
        await station.tick()
        wall.advance(120)  # down past LOS
        again = Recorder()
        restarted = Station(clock, again, redis)  # type: ignore[arg-type]
        await restarted.load()
        await restarted.tick()
        assert again.types() == [events.SIGNAL_LOSE]

    async def test_gate_by_the_time_sent(self) -> None:
        """One RF consumer serves both directions: each record goes by its topic (#26)."""
        clock, _ = clock_at(at(50))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        await station.handle_schedule(
            schedule_event(schedule(1, contact("c-0000000000000001", 100, 700))),
            record("mission-planning.contact-schedule.v1", 0),
        )
        await station.handle_rf(uplink(at(99)), record("command-control.uplink.v1", 1))
        await station.handle_rf(uplink(at(100)), record("command-control.uplink.v1", 2))
        await station.handle_rf(downlink(at(699)), record("spacecraft.space-downlink.v1", 7))
        await station.handle_rf(downlink(at(700)), record("spacecraft.space-downlink.v1", 8))
        await station.handle_rf(uplink(at(300), "102"), record("command-control.uplink.v1", 3))

        assert [(topic, event.type) for topic, _, event in recorder.sent] == [
            ("ground.space-uplink.v1", events.TELECOMMAND_FORWARD),
            ("ground.downlink.v1", events.TELEMETRY_FORWARD),
        ]
        forwarded_tc = recorder.sent[0][2]
        assert forwarded_tc.time == at(100)
        assert forwarded_tc.traceparent == PARENT
        assert forwarded_tc.data == uplink(at(100)).data  # unchanged
        frame = recorder.sent[1][2].data_as(DownlinkFrame)
        assert (frame.contact_id, frame.antenna, frame.frame_seq) == (
            "c-0000000000000001",
            "SVB-1",
            3,
        )
        assert recorder.sent[1][2].time == at(699)
        assert redis.strings[Ground.offset("command-control.uplink.v1", 0)] == "3"
        assert redis.strings[Ground.offset("spacecraft.space-downlink.v1", 0)] == "8"

    async def test_invalid_payloads_are_skipped(self) -> None:
        clock, _ = clock_at(at(50))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        bad = uplink(at(100)).model_copy(update={"data": {"scid": "101"}})
        await station.handle_uplink(bad, record("command-control.uplink.v1", 1))
        await station.handle_schedule(
            schedule_event(schedule(1)).model_copy(update={"data": {}}),
            record("mission-planning.contact-schedule.v1", 9),
        )
        assert recorder.sent == []
        assert redis.strings[Ground.offset("command-control.uplink.v1", 0)] == "1"
        assert Ground.SCHEDULES not in redis.hashes


def test_links_api() -> None:
    app = create_app(offline_settings(SERVICE))
    clock: SimClock = app.state.runtime.clock
    station = Station(clock, Recorder(), FakeRedis())  # type: ignore[arg-type]
    app.state.station = station
    with TestClient(app) as client:
        assert client.get("/v1/links").status_code == 503
        clock.set_anchor(Anchor(at(300), clock.wall.now(), 10, True, 1))
        assert client.get("/v1/links").json()["type"].endswith("state-not-ready")
        client.portal.call(station.load)  # type: ignore[union-attr]
        station.links.apply(schedule(1, contact("c-0000000000000001", 100, 700)), at(0))
        station.links.apply(schedule(1, contact("c-0000000000000009", 400, 900), scid="102"), at(0))
        assert client.get("/v1/links").json() == {
            "links": [
                {
                    "scid": "101",
                    "contact_id": "c-0000000000000001",
                    "antenna": "SVB-1",
                    "aos": "2027-01-04T01:01:40.000Z",
                    "los": "2027-01-04T01:11:40.000Z",
                }
            ]
        }


# ---------------------------------------------------------------------- faults (design.md §6.7)


def fault(kind: LinkFaultKind, posted: float, seconds: float = 0) -> LinkFault:
    return LinkFault(f"f-{kind}", kind, at(posted), seconds)


def kinds(signals: list[Any]) -> list[tuple[str, datetime | None]]:
    return [
        (s.kind, s.record.acquired_at if s.kind == "acquire" else s.record.lost_at) for s in signals
    ]


class TestLinkFaults:
    def links(self) -> Links:
        links = Links()
        links.apply(
            schedule(
                1,
                contact("c-0000000000000001", 100, 700),
                contact("c-0000000000000002", 1000, 1600),
            ),
            at(0),
        )
        return links

    def test_no_link_never_acquires_and_drops_rf(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("no-link", 50))
        assert links.next_due(at(50)) == at(1000)  # c-0000000000000001 is skipped
        for t in (100, 400, 699):
            assert links.signals(at(t)) == []
            assert links.link("101", at(t)) is None
        assert kinds(links.signals(at(1000))) == [
            ("acquire", at(1000))
        ]  # c-0000000000000002 untouched

    def test_no_link_while_acquired_loses_at_once(self) -> None:
        links = self.links()
        links.signals(at(100))
        links.add_fault("101", "c-0000000000000001", fault("no-link", 300))
        assert links.next_due(at(300)) == at(300)
        assert kinds(links.signals(at(300.2))) == [("lose", at(300))]
        assert links.link("101", at(300)) is None
        assert links.link("101", at(299)) is not None  # frames sampled before still pass
        assert links.signals(at(400)) == []

    def test_drop_early_loses_that_long_before_los(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("drop-early", 50, seconds=120))
        assert kinds(links.signals(at(100))) == [("acquire", at(100))]
        assert links.next_due(at(200)) == at(580)
        assert links.link("101", at(579.9)) is not None
        assert links.link("101", at(580)) is None
        assert kinds(links.signals(at(580.3))) == [("lose", at(580))]
        assert links.signals(at(700)) == []

    def test_drop_early_whose_time_has_passed_loses_at_once(self) -> None:
        links = self.links()
        links.signals(at(100))
        links.add_fault("101", "c-0000000000000001", fault("drop-early", 650, seconds=120))
        assert kinds(links.signals(at(650))) == [("lose", at(650))]

    def test_late_aos_acquires_that_long_after_aos(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 50, seconds=45))
        assert links.next_due(at(60)) == at(145)
        assert links.signals(at(100)) == []
        assert links.link("101", at(144)) is None
        assert links.link("101", at(145)) is not None
        assert kinds(links.signals(at(145.5))) == [("acquire", at(145))]
        assert kinds(links.signals(at(700))) == [("lose", at(700))]

    def test_late_aos_past_los_never_acquires(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 50, seconds=600))
        assert links.signals(at(650)) == []
        assert links.signals(at(700)) == []

    def test_late_aos_posted_while_acquired_changes_nothing(self) -> None:
        links = self.links()
        links.signals(at(100))
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 200, seconds=300))
        assert links.link("101", at(250)) is not None
        assert links.signals(at(300)) == []
        assert kinds(links.signals(at(700))) == [("lose", at(700))]

    def test_late_aos_and_drop_early_together(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 50, seconds=100))
        links.add_fault("101", "c-0000000000000001", fault("drop-early", 50, seconds=100))
        assert kinds(links.signals(at(200))) == [("acquire", at(200))]
        assert kinds(links.signals(at(600))) == [("lose", at(600))]

    def test_a_newer_fault_of_a_kind_replaces_the_older(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 50, seconds=100))
        links.add_fault("101", "c-0000000000000001", fault("late-aos", 60, seconds=10))
        assert kinds(links.signals(at(110))) == [("acquire", at(110))]

    def test_faults_on_another_spacecraft_or_contact_do_not_apply(self) -> None:
        links = self.links()
        links.add_fault("102", "c-0000000000000001", fault("no-link", 50))
        links.add_fault("101", "c-0000000000000009", fault("no-link", 50))
        assert kinds(links.signals(at(100))) == [("acquire", at(100))]

    def test_clear_lets_a_contact_under_way_be_acquired_now(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("no-link", 50))
        assert links.signals(at(200)) == []
        assert links.clear_faults(at(300)) == 1
        assert links.faults == {}
        assert kinds(links.signals(at(300.5))) == [("acquire", at(300))]

    def test_a_contact_lost_early_stays_down_after_clear(self) -> None:
        links = self.links()
        links.add_fault("101", "c-0000000000000001", fault("drop-early", 50, seconds=400))
        links.signals(at(100))
        assert kinds(links.signals(at(300))) == [("lose", at(300))]
        links.clear_faults(at(350))
        assert links.link("101", at(400)) is None
        assert links.signals(at(400)) == []
        assert links.next_due(at(400)) == at(1000)


class TestStationFaults:
    async def started(self, sim: float) -> tuple[Station, ManualWallClock, FakeRedis, Recorder]:
        clock, wall = clock_at(at(sim))
        redis, recorder = FakeRedis(), Recorder()
        station = Station(clock, recorder, redis)  # type: ignore[arg-type]
        await station.load()
        await station.handle_schedule(
            schedule_event(schedule(1, contact("c-0000000000000001", 100, 700))),
            record("mission-planning.contact-schedule.v1", 0),
        )
        return station, wall, redis, recorder

    async def test_a_fault_mid_contact_publishes_signal_lose_at_once(self) -> None:
        station, wall, redis, recorder = await self.started(150)
        runner = asyncio.create_task(station.run())
        try:
            await until(lambda: recorder.types() == [events.SIGNAL_ACQUIRE])
            # 40 s simulated at 10x; 4 s real, short of SimClock's 5 s re-arm, so the wake
            # never meets a wall-clock wake-up in the same loop iteration.
            wall.advance(4)
            fault_id = await station.inject("101", "c-0000000000000001", "no-link")
            assert str(uuid.UUID(fault_id)) == fault_id
            await until(lambda: len(recorder.sent) == 2)
            lose = recorder.sent[1][2]
            assert lose.type == events.SIGNAL_LOSE
            assert lose.data_as(ContactSignal).time == at(190)
            assert redis.sets[Ground.CONTACTS_ACQUIRED] == set()
            await station.handle_uplink(uplink(at(191)), record("command-control.uplink.v1", 1))
            assert len(recorder.sent) == 2  # dropped
        finally:
            runner.cancel()

    async def test_drop_early_then_restart_publishes_nothing_twice(self) -> None:
        station, wall, redis, recorder = await self.started(100)
        await station.inject("101", "c-0000000000000001", "drop-early", 300)
        await station.tick()
        wall.advance(31)  # 410 s simulated: past LOS - 300
        await station.tick()
        assert recorder.types() == [events.SIGNAL_ACQUIRE, events.SIGNAL_LOSE]
        assert recorder.sent[1][2].data_as(ContactSignal).time == at(400)  # LOS - 300

        again = Recorder()
        restarted = Station(station._clock, again, redis)  # type: ignore[arg-type]
        await restarted.load()  # the fault is gone (memory only); the record remains
        await restarted.tick()
        wall.advance(30)
        await restarted.tick()
        assert again.sent == []
        assert restarted.links.link("101", at(500)) is None


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "no-link", "scid": "101", "contact_id": "c-0000000000000001"},
        {
            "kind": "drop-early",
            "scid": "101",
            "contact_id": "c-0000000000000001",
            "seconds_before_los": 60,
        },
        {"kind": "late-aos", "scid": "101", "contact_id": "c-0000000000000001", "seconds": 30.5},
        {"kind": "clear"},
    ],
)
def test_faults_api_accepts(body: dict[str, Any]) -> None:
    app = create_app(offline_settings(SERVICE))
    clock: SimClock = app.state.runtime.clock
    station = Station(clock, Recorder(), FakeRedis())  # type: ignore[arg-type]
    app.state.station = station
    with TestClient(app) as client:
        assert client.post("/v1/faults", json=body).status_code == 503
        clock.set_anchor(Anchor(at(300), clock.wall.now(), 10, True, 1))
        client.portal.call(station.load)  # type: ignore[union-attr]
        resp = client.post("/v1/faults", json=body)
        assert resp.status_code == 202, resp.text
        assert resp.json()["kind"] == body["kind"]
        uuid.UUID(resp.json()["fault_id"])
        if body["kind"] == "clear":
            assert station.links.faults == {}
        else:
            (faults,) = station.links.faults.values()
            (posted,) = faults.by_kind.values()
            assert (posted.kind, posted.posted_at) == (body["kind"], at(300))
            assert posted.seconds == body.get("seconds", body.get("seconds_before_los", 0))


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kind": "link-loss", "scid": "101", "contact_id": "c-0000000000000001"},
        {"kind": "no-link", "scid": "101"},
        {"kind": "no-link", "scid": "101", "contact_id": "C 1"},
        {"kind": "no-link", "scid": "101", "contact_id": "c-0000000000000001", "seconds": 5},
        {"kind": "no-link", "scid": "101", "contact_id": "c-0000000000000001", "count": 2},
        {"kind": "drop-early", "scid": "101", "contact_id": "c-0000000000000001"},
        {
            "kind": "drop-early",
            "scid": "101",
            "contact_id": "c-0000000000000001",
            "seconds_before_los": 0,
        },
        {"kind": "drop-early", "scid": "101", "contact_id": "c-0000000000000001", "seconds": 60},
        {"kind": "late-aos", "scid": "101", "contact_id": "c-0000000000000001", "seconds": -1},
        {"kind": "late-aos", "scid": "101", "contact_id": "c-0000000000000001", "seconds": 1e9},
        {"kind": "clear", "scid": "101"},
    ],
)
def test_faults_api_rejects(body: dict[str, Any]) -> None:
    app = create_app(offline_settings(SERVICE))
    clock: SimClock = app.state.runtime.clock
    station = Station(clock, Recorder(), FakeRedis())  # type: ignore[arg-type]
    app.state.station = station
    clock.set_anchor(Anchor(at(300), clock.wall.now(), 10, True, 1))
    with TestClient(app) as client:
        client.portal.call(station.load)  # type: ignore[union-attr]
        resp = client.post("/v1/faults", json=body)
        assert resp.status_code == 422, resp.text
        assert resp.headers["content-type"] == "application/problem+json"
        assert station.links.faults == {}
