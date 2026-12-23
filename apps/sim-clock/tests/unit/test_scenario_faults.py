"""The scenario runner's scripted faults (design.md §6.8, REQ-704)."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from contracts import CloudEvent
from fastapi.testclient import TestClient
from service_kit.fakes import FakeRedis
from service_kit.redis_keys import SimClock as Keys
from service_kit.testing import offline_settings
from sim_clock.faults import FaultRunner, RedisFaultStore, SavedFaults
from sim_clock.main import SERVICE, create_app
from sim_clock.scenario import Scenario, ScenarioClock, ScenarioFault, load_scenario
from sim_clock.service import ClockService
from simclock import Anchor, ManualWallClock, SimClock

pytestmark = [pytest.mark.req("REQ-704"), pytest.mark.req("REQ-703")]

REPO = Path(__file__).resolve().parents[4]
WALL0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
START = datetime(2027, 1, 4, tzinfo=UTC)


def fault(at_s: float, target: str = "command-control", kind: str = "fail-step") -> ScenarioFault:
    return ScenarioFault.model_validate(
        {
            "at": START + timedelta(seconds=at_s),
            "target": target,
            "fault": {"kind": kind, "scid": "101", "procedure_id": "no-operation", "step": 1},
        }
    )


class MemoryFaultStore:
    def __init__(self, saved: SavedFaults | None = None) -> None:
        self.saved = saved or SavedFaults([], {}, set())
        self.fail_add = False

    async def load(self) -> SavedFaults:
        return SavedFaults(
            list(self.saved.added), dict(self.saved.posted), set(self.saved.rejected)
        )

    async def add(self, fault: ScenarioFault) -> int:
        if self.fail_add:
            raise ConnectionError("redis down")
        self.saved.added.append(fault)
        return len(self.saved.added) - 1

    async def mark_posted(self, index: int, posted_at: datetime) -> None:
        self.saved.posted[index] = posted_at

    async def mark_rejected(self, index: int) -> None:
        self.saved.rejected.add(index)


class ScriptedPoster:
    """Answers each post with the next scripted status (202 once the script runs out)."""

    def __init__(self, statuses: list[int | Exception] | None = None) -> None:
        self.statuses = list(statuses or [])
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.posted = asyncio.Event()

    async def post(self, target: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        self.posts.append((target, dict(body)))
        self.posted.set()
        outcome = self.statuses.pop(0) if self.statuses else 202
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, {"fault_id": f"f-{len(self.posts)}", "kind": body["kind"]}


class MemoryStore:
    def __init__(self) -> None:
        self.anchor: Anchor | None = None

    async def load(self) -> Anchor | None:
        return self.anchor

    async def save(self, anchor: Anchor) -> None:
        self.anchor = anchor


class MemoryPublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, CloudEvent]] = []

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        self.sent.append((topic, key, event))


def scenario() -> ScenarioClock:
    return ScenarioClock(start_time=START, speed=10, paused=False)


def clock(speed: float = 10, paused: bool = False) -> tuple[SimClock, ManualWallClock]:
    wall = ManualWallClock(WALL0)
    sim = SimClock(wall)
    sim.set_anchor(Anchor(START, WALL0, speed, paused, 1))
    return sim, wall


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def started(
    faults: tuple[ScenarioFault, ...],
    *,
    store: MemoryFaultStore | None = None,
    poster: ScriptedPoster | None = None,
    speed: float = 10,
) -> tuple[FaultRunner, SimClock, ManualWallClock, MemoryFaultStore, ScriptedPoster]:
    sim, wall = clock(speed)
    store = store or MemoryFaultStore()
    poster = poster or ScriptedPoster()
    runner = FaultRunner(sim, lambda: faults, store, poster, rng=random.Random(1))
    await runner.start()
    await settle()
    return runner, sim, wall, store, poster


def states(runner: FaultRunner) -> list[tuple[int, str]]:
    return [(entry.index, state) for entry, state, _ in runner.entries()]


async def test_posts_each_entry_once_when_simulated_time_reaches_it() -> None:
    runner, _, wall, store, poster = await started((fault(30), fault(10, "ground", "no-link")))
    assert poster.posts == []
    wall.advance(0.99)  # 9.9 s simulated at 10x
    await settle()
    assert poster.posts == []
    wall.advance(0.01)
    await settle()
    assert [target for target, _ in poster.posts] == ["ground"]
    assert states(runner) == [(0, "pending"), (1, "posted")]
    wall.advance(2)
    await settle()
    assert [target for target, _ in poster.posts] == ["ground", "command-control"]
    assert set(store.saved.posted) == {0, 1}
    assert store.saved.posted[0] == START + timedelta(seconds=30)
    wall.advance(100)
    await settle()
    assert len(poster.posts) == 2
    await runner.stop()


async def test_follows_a_speed_change() -> None:
    runner, sim, wall, _, poster = await started((fault(60),))
    wall.advance(1)  # 10 s simulated
    await settle()
    sim.set_anchor(Anchor(START + timedelta(seconds=10), wall.now(), 1, False, 2))
    await settle()
    wall.advance(49)  # 49 s simulated at 1x: 59 s
    await settle()
    assert poster.posts == []
    wall.advance(1)
    await settle()
    assert len(poster.posts) == 1
    await runner.stop()


async def test_nothing_is_posted_while_paused() -> None:
    runner, sim, wall, _, poster = await started((fault(5),))
    sim.set_anchor(Anchor(START, wall.now(), 10, True, 2))
    wall.advance(100)
    await settle()
    assert poster.posts == []
    sim.set_anchor(Anchor(START, wall.now(), 10, False, 3))
    wall.advance(0.5)
    await settle()
    assert len(poster.posts) == 1
    await runner.stop()


async def test_a_restart_does_not_post_again() -> None:
    store = MemoryFaultStore(SavedFaults([], {0: START}, set()))
    runner, _, wall, _, poster = await started((fault(0), fault(1)), store=store)
    wall.advance(1)
    await settle()
    assert [body["kind"] for _, body in poster.posts] == ["fail-step"]
    assert states(runner) == [(0, "posted"), (1, "posted")]
    await runner.stop()


async def test_a_failed_post_is_retried_with_backoff_until_it_succeeds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    poster = ScriptedPoster([ConnectionRefusedError(), 503])
    runner, _, _, store, _ = await started((fault(0),), poster=poster)
    for _ in range(200):
        if 0 in store.saved.posted:
            break
        await asyncio.sleep(0.01)
    assert len(poster.posts) == 3
    assert states(runner) == [(0, "posted")]
    actions = [getattr(r, "event.action", None) for r in caplog.records]
    assert actions.count("fault-not-posted") == 2
    posted = [r for r in caplog.records if getattr(r, "event.action", None) == "fault-posted"]
    assert posted[0].details["target"] == "command-control"  # type: ignore[attr-defined]
    assert posted[0].details["kind"] == "fail-step"  # type: ignore[attr-defined]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    await runner.stop()


@pytest.mark.parametrize("status", [422, 404])
async def test_a_refused_fault_is_an_error_and_not_retried(
    caplog: pytest.LogCaptureFixture, status: int
) -> None:
    caplog.set_level(logging.INFO)
    poster = ScriptedPoster([status])
    runner, _, wall, store, _ = await started((fault(0),), poster=poster)
    wall.advance(100)
    await asyncio.sleep(0.05)
    assert len(poster.posts) == 1
    assert states(runner) == [(0, "rejected")]
    assert store.saved.rejected == {0}
    (error,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert getattr(error, "event.action") == "fault-rejected"
    await runner.stop()


async def test_an_added_entry_wakes_the_runner_and_survives_a_restart() -> None:
    runner, _, wall, store, poster = await started((fault(1000),))
    wall.advance(1)  # 10 s simulated
    entry = await runner.add(fault(5, "spacecraft", "reject-command"))
    assert entry.index == 1
    assert entry.source == "added"
    await settle()
    assert [target for target, _ in poster.posts] == ["spacecraft"]
    await runner.stop()
    again, _, _, _, poster2 = await started((fault(1000),), store=store)
    assert states(again) == [(0, "pending"), (1, "posted")]
    assert poster2.posts == []
    await again.stop()


async def test_add_fails_with_503_when_redis_is_down() -> None:
    store = MemoryFaultStore()
    store.fail_add = True
    runner, *_ = await started((), store=store)
    with pytest.raises(Exception, match="fault wasn't added"):
        await runner.add(fault(1))
    assert runner.entries() == []
    await runner.stop()


async def test_redis_store_round_trip() -> None:
    redis = FakeRedis()
    store = RedisFaultStore(redis)  # type: ignore[arg-type]
    assert await store.add(fault(3)) == 0
    assert await store.add(fault(4, "ground", "no-link")) == 1
    await store.mark_posted(0, START + timedelta(seconds=3))
    await store.mark_rejected(2)
    saved = await store.load()
    assert [f.fault["kind"] for f in saved.added] == ["fail-step", "no-link"]
    assert saved.posted == {0: START + timedelta(seconds=3)}
    assert saved.rejected == {2}
    assert set(redis.lists) | set(redis.sets) | set(redis.hashes) <= {
        Keys.FAULTS_ADDED,
        Keys.FAULTS_POSTED,
        Keys.FAULTS_POSTED_AT,
        Keys.FAULTS_REJECTED,
    }


def test_the_default_scenario_has_no_faults() -> None:
    assert load_scenario(REPO / "content", "default").faults == ()


def test_a_scenario_fault_needs_a_known_target_and_a_kind() -> None:
    base = {"scenario": "s", "clock": {"start_time": "2027-01-04T00:00:00Z", "speed": 10}}
    ok = Scenario.model_validate(
        base
        | {
            "faults": [
                {
                    "at": "2027-01-04T00:01:00Z",
                    "target": "ground",
                    "fault": {"kind": "no-link", "scid": "101", "contact_id": "C-1"},
                }
            ]
        }
    )
    assert ok.faults[0].kind == "no-link"
    for bad in (
        {"at": "2027-01-04T00:01:00Z", "target": "mission-planning", "fault": {"kind": "x"}},
        {"at": "2027-01-04T00:01:00Z", "target": "ground", "fault": {"scid": "101"}},
        {"at": "2027-01-04T00:01:00Z", "target": "ground", "fault": {"kind": "x"}, "y": 1},
    ):
        with pytest.raises(ValueError, match="validation error"):
            Scenario.model_validate(base | {"faults": [bad]})


class TestRoutes:
    @pytest.fixture
    def client(self) -> TestClient:
        self.poster = ScriptedPoster()
        app = create_app(
            offline_settings(SERVICE),
            store=MemoryStore(),
            publisher=MemoryPublisher(),
            content_dir=REPO / "content",
            fault_store=MemoryFaultStore(),
            poster=self.poster,
        )
        return TestClient(app)

    @staticmethod
    def wait(client: TestClient, path: str) -> None:
        for _ in range(200):
            if client.get(path).status_code == 200:
                return
            time.sleep(0.01)
        raise AssertionError(f"{path} never answered")

    def test_post_then_get(self, client: TestClient) -> None:
        with client:
            self.wait(client, "/v1/clock")
            self.wait(client, "/v1/scenario/faults")
            assert client.get("/v1/scenario/faults").json() == {"faults": []}
            body = {
                "at": "2027-01-04T00:00:00.000Z",
                "target": "ground",
                "fault": {"kind": "no-link", "scid": "101", "contact_id": "C-101-0001"},
            }
            created = client.post(
                "/v1/scenario/faults", json=body, headers={"Idempotency-Key": "a"}
            )
            assert created.status_code == 201
            assert created.json() == body | {
                "index": 0,
                "source": "added",
                "state": "pending",
                "posted_at": None,
            }
            again = client.post("/v1/scenario/faults", json=body, headers={"Idempotency-Key": "a"})
            assert again.json() == created.json()
            for _ in range(200):
                listed = client.get("/v1/scenario/faults").json()["faults"]
                if listed[0]["state"] == "posted":
                    break
                time.sleep(0.01)
            assert len(listed) == 1
            assert listed[0]["state"] == "posted"
            assert listed[0]["posted_at"].endswith("Z")
            assert self.poster.posts == [("ground", body["fault"])]

    @pytest.mark.parametrize(
        "body",
        [
            {"at": "2027-01-04T00:00:00Z", "target": "ground", "fault": {}},
            {"at": "2027-01-04T00:00:00Z", "target": "sim-clock", "fault": {"kind": "x"}},
            {"at": "soon", "target": "ground", "fault": {"kind": "x"}},
            {"at": "2027-01-04T00:00:00Z", "target": "ground", "fault": {"kind": "x"}, "z": 1},
            {"target": "ground", "fault": {"kind": "x"}},
        ],
    )
    def test_bad_entries_are_422(self, client: TestClient, body: dict[str, Any]) -> None:
        with client:
            self.wait(client, "/v1/scenario/faults")
            response = client.post("/v1/scenario/faults", json=body)
            assert response.status_code == 422
            assert response.headers["content-type"] == "application/problem+json"
            assert client.get("/v1/scenario/faults").json() == {"faults": []}


async def test_recovers_the_anchor_from_the_topic_when_redis_lost_it() -> None:
    on_topic = Anchor(START + timedelta(hours=2), WALL0 - timedelta(seconds=10), 30, False, 9)

    async def recover() -> Anchor | None:
        return on_topic

    store, publisher = MemoryStore(), MemoryPublisher()
    service = ClockService(SimClock(ManualWallClock(WALL0)), store, publisher, scenario, recover)
    await service.initialise()
    assert store.anchor == on_topic
    assert service.clock.now() == START + timedelta(hours=2, minutes=5)
    assert publisher.sent[0][2].data["clock_version"] == 9  # type: ignore[index]


async def test_starts_from_the_scenario_when_the_topic_is_empty_too() -> None:
    async def recover() -> Anchor | None:
        return None

    store = MemoryStore()
    service = ClockService(
        SimClock(ManualWallClock(WALL0)), store, MemoryPublisher(), scenario, recover
    )
    await service.initialise()
    assert store.anchor is not None
    assert store.anchor.clock_version == 1
