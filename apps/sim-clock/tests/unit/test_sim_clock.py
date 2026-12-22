from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from contracts import ClockSet, CloudEvent, events
from fastapi.testclient import TestClient
from service_kit.problem import ProblemError
from service_kit.testing import offline_settings, smoke_check
from sim_clock.main import SERVICE, create_app
from sim_clock.scenario import ScenarioClock, load_scenario
from sim_clock.service import ClockService
from simclock import Anchor, ManualWallClock, SimClock

pytestmark = pytest.mark.req("REQ-702")

REPO = Path(__file__).resolve().parents[4]
WALL0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
START = datetime(2027, 1, 4, tzinfo=UTC)


class MemoryStore:
    def __init__(self, anchor: Anchor | None = None, *, fail: bool = False) -> None:
        self.anchor = anchor
        self.fail = fail
        self.saves: list[Anchor] = []

    async def load(self) -> Anchor | None:
        return self.anchor

    async def save(self, anchor: Anchor) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.anchor = anchor
        self.saves.append(anchor)


class MemoryPublisher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[str, str, CloudEvent]] = []

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        if self.fail:
            raise ConnectionError("kafka down")
        self.sent.append((topic, key, event))


def scenario() -> ScenarioClock:
    return ScenarioClock(start_time=START, speed=10, paused=False)


def make_service(
    store: MemoryStore, publisher: MemoryPublisher
) -> tuple[ClockService, ManualWallClock]:
    wall = ManualWallClock(WALL0)
    return ClockService(SimClock(wall), store, publisher, scenario), wall


def test_default_scenario_file() -> None:
    clock = load_scenario(REPO / "content", "default").clock
    assert clock == ScenarioClock(start_time=START, speed=10, paused=False)


@pytest.mark.parametrize(("speed", "valid"), [(30, True), (30.5, False), (60, False)])
def test_scenario_speed_is_at_most_30(tmp_path: Path, speed: float, valid: bool) -> None:
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "fast.yaml").write_text(
        f"scenario: fast\nclock:\n  start_time: '2027-01-04T00:00:00Z'\n  speed: {speed}\n",
        encoding="utf-8",
    )
    if valid:
        assert load_scenario(tmp_path, "fast").clock.speed == speed
    else:
        with pytest.raises(ValueError, match="less than or equal to 30"):
            load_scenario(tmp_path, "fast")


@pytest.mark.parametrize("name", ["../etc", "a/b", ""])
def test_scenario_name_must_be_an_id(name: str) -> None:
    with pytest.raises(ValueError, match="scenario"):
        load_scenario(REPO / "content", name)


async def test_starts_from_scenario_saves_then_publishes() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    assert store.saves == [Anchor(START, WALL0, 10, False, 1)]
    topic, key, event = publisher.sent[0]
    assert (topic, key, event.type, event.source) == (
        "sim-clock.clock.v1",
        "clock",
        events.CLOCK_SET,
        "sim-clock",
    )
    assert event.time == START
    assert event.data_as(ClockSet).clock_version == 1
    assert service.clock.now() == START
    assert await service.check()


async def test_restores_anchor_from_store_and_republishes() -> None:
    saved = Anchor(START + timedelta(hours=1), WALL0 - timedelta(minutes=1), 30, False, 5)
    store, publisher = MemoryStore(saved), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    assert store.saves == []  # nothing new to save
    assert publisher.sent[0][2].data_as(ClockSet).clock_version == 5
    # Time continued while sim-clock was down: one real minute at 30x.
    assert service.clock.now() == START + timedelta(hours=1, minutes=30)


async def test_speed_change_takes_effect_250_ms_later() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, wall = make_service(store, publisher)
    await service.initialise()
    wall.advance(6)  # 60 s simulated at 10x
    new = await service.change(speed=30, paused=None)
    effective = wall.now() + timedelta(seconds=0.25)
    assert new == Anchor(START + timedelta(seconds=62.5), effective, 30, False, 2)
    assert store.anchor == new
    assert publisher.sent[-1][2].data_as(ClockSet).clock_version == 2
    assert service.clock.anchor.speed == 10  # type: ignore[union-attr]
    wall.advance(0.25)
    assert service.clock.anchor == new
    wall.advance(1)  # 30 s simulated at 30x
    assert service.clock.now() == START + timedelta(seconds=92.5)


async def test_a_change_continues_from_a_pending_one() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, wall = make_service(store, publisher)
    await service.initialise()
    first = await service.change(speed=30, paused=None)
    wall.advance(0.1)
    second = await service.change(speed=1, paused=None)
    assert second.sim_epoch == first.sim_at(second.wall_anchor)
    assert second.clock_version == 3


async def test_a_change_to_the_same_setting_changes_nothing() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    pending = await service.change(speed=30, paused=None)
    sent = len(publisher.sent)
    assert await service.change(speed=30, paused=False) == pending
    assert await service.change(speed=None, paused=False) == pending
    assert len(publisher.sent) == sent
    assert store.anchor == pending


async def test_pause_freezes_at_sim_epoch_and_resume_continues() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, wall = make_service(store, publisher)
    await service.initialise()
    wall.advance(1)
    paused = await service.change(speed=None, paused=True)
    assert paused.paused
    assert paused.sim_epoch == START + timedelta(seconds=12.5)
    assert paused.wall_anchor == wall.now() + timedelta(seconds=0.25)
    wall.advance(100)
    assert service.clock.now() == paused.sim_epoch
    resumed = await service.change(speed=None, paused=False)
    assert resumed.clock_version == 3
    assert resumed.sim_epoch == paused.sim_epoch
    wall.advance(1.25)
    assert service.clock.now() == START + timedelta(seconds=22.5)


async def test_restart_republishes_a_change_still_pending() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    new = await service.change(speed=30, paused=None)
    again = MemoryPublisher()
    restarted, _ = make_service(store, again)
    await restarted.initialise()
    assert again.sent[0][2].data_as(ClockSet) == ClockSet(
        sim_epoch=new.sim_epoch,
        wall_anchor=new.wall_anchor,
        speed=30,
        paused=False,
        clock_version=2,
    )


async def test_change_refused_when_redis_down() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    store.fail = True
    with pytest.raises(ProblemError) as raised:
        await service.change(speed=20, paused=None)
    assert raised.value.status == 503
    assert service.current is not None
    assert service.current.clock_version == 1  # unchanged
    assert len(publisher.sent) == 1


async def test_change_kept_and_republished_when_kafka_down() -> None:
    store, publisher = MemoryStore(), MemoryPublisher()
    service, _ = make_service(store, publisher)
    await service.initialise()
    publisher.fail = True
    with pytest.raises(ProblemError) as raised:
        await service.change(speed=20, paused=None)
    assert raised.value.code == "clock-not-published"
    assert not await service.check()
    publisher.fail = False
    for _ in range(100):
        if await service.check():
            break
        await asyncio.sleep(0.05)
    assert await service.check()
    assert publisher.sent[-1][2].data_as(ClockSet).clock_version == 2
    await service.stop()


async def test_change_before_start_is_refused() -> None:
    service, _ = make_service(MemoryStore(), MemoryPublisher())
    with pytest.raises(ProblemError) as raised:
        await service.change(speed=20, paused=None)
    assert raised.value.code == "clock-unknown"


def test_standard_endpoints() -> None:
    smoke_check(lambda settings: create_app(settings, content_dir=REPO / "content"), SERVICE)


class TestPutClock:
    @pytest.fixture
    def client(self) -> TestClient:
        app = create_app(
            offline_settings(SERVICE),
            store=MemoryStore(),
            publisher=MemoryPublisher(),
            content_dir=REPO / "content",
        )
        return TestClient(app)

    def wait_for_clock(self, client: TestClient) -> None:
        for _ in range(100):
            if client.get("/v1/clock").status_code == 200:
                return
            time.sleep(0.01)
        raise AssertionError("clock never started")

    def test_put_speed_and_pause(self, client: TestClient) -> None:
        with client:
            self.wait_for_clock(client)
            body = client.put("/v1/clock", json={"speed": 30}).json()
            assert body["speed"] == 30
            assert body["clock_version"] == 2
            assert body["paused"] is False
            assert set(body) == {"sim_epoch", "wall_anchor", "speed", "paused", "clock_version"}
            paused = client.put("/v1/clock", json={"paused": True}).json()
            assert paused["paused"] is True
            assert paused["clock_version"] == 3
            assert client.get("/v1/clock").json()["clock_version"] == 1  # not yet in effect
            time.sleep(0.3)
            view = client.get("/v1/clock").json()
            assert (view["clock_version"], view["paused"]) == (3, True)
            assert view["sim_time"] == paused["sim_epoch"]

    @pytest.mark.parametrize(
        "body",
        [
            {"speed": 0},
            {"speed": -1},
            {"speed": 30.5},
            {"speed": 60},  # the maximum before BD-99
            {},
            {"speed": "fast"},
            {"x": 1},
        ],
    )
    def test_invalid_change_is_422_problem(
        self, client: TestClient, body: dict[str, object]
    ) -> None:
        with client:
            self.wait_for_clock(client)
            response = client.put("/v1/clock", json=body)
            assert response.status_code == 422
            assert response.headers["content-type"] == "application/problem+json"
            problem = response.json()
            assert problem["status"] == 422
            assert problem["type"] == "urn:passplan:problem:validation-error"
            assert client.get("/v1/clock").json()["clock_version"] == 1

    def test_idempotency_key_replays(self, client: TestClient) -> None:
        with client:
            self.wait_for_clock(client)
            headers = {"Idempotency-Key": "k-1"}
            first = client.put("/v1/clock", json={"speed": 20}, headers=headers).json()
            second = client.put("/v1/clock", json={"speed": 20}, headers=headers).json()
            assert first == second
            assert first["clock_version"] == 2
            time.sleep(0.3)
            assert client.get("/v1/clock").json()["clock_version"] == 2
            reused = client.put("/v1/clock", json={"speed": 30}, headers=headers)
            assert reused.status_code == 422
