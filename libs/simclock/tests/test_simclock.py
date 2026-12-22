from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from simclock import Anchor, ClockNotSetError, ManualWallClock, SimClock

pytestmark = pytest.mark.req("REQ-702")

WALL0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
SIM0 = datetime(2027, 1, 4, tzinfo=UTC)


def anchor(speed: float = 10.0, *, paused: bool = False, version: int = 1) -> Anchor:
    return Anchor(SIM0, WALL0, speed, paused, version)


async def settle() -> None:
    """Let every ready task run until they all wait again."""
    for _ in range(10):
        await asyncio.sleep(0)


class TestAnchor:
    def test_sim_time_runs_at_speed(self) -> None:
        a = anchor(10)
        assert a.sim_at(WALL0) == SIM0
        assert a.sim_at(WALL0 + timedelta(seconds=3)) == SIM0 + timedelta(seconds=30)

    def test_paused_is_frozen(self) -> None:
        a = anchor(10, paused=True)
        assert a.sim_at(WALL0 + timedelta(hours=1)) == SIM0
        assert a.wall_at(SIM0 + timedelta(seconds=1)) is None
        assert a.wall_delay(SIM0 + timedelta(seconds=1), WALL0) is None

    def test_wall_at_inverts_sim_at(self) -> None:
        a = anchor(60)
        assert a.wall_at(SIM0 + timedelta(minutes=1)) == WALL0 + timedelta(seconds=1)

    def test_wall_delay(self) -> None:
        a = anchor(10)
        assert a.wall_delay(SIM0 + timedelta(seconds=100), WALL0 + timedelta(seconds=5)) == 5.0
        assert a.wall_delay(SIM0, WALL0 + timedelta(seconds=1)) == -1.0

    def test_reanchor_keeps_time_continuous(self) -> None:
        a = anchor(10)
        wall = WALL0 + timedelta(seconds=6)
        b = a.reanchor(wall, speed=60)
        assert b.sim_epoch == SIM0 + timedelta(seconds=60)
        assert b.wall_anchor == wall
        assert (b.speed, b.paused, b.clock_version) == (60, False, 2)
        assert b.sim_at(wall) == a.sim_at(wall)

    def test_pause_then_resume_continues_from_pause_point(self) -> None:
        a = anchor(10)
        paused = a.reanchor(WALL0 + timedelta(seconds=1), paused=True)
        assert paused.sim_at(WALL0 + timedelta(seconds=100)) == SIM0 + timedelta(seconds=10)
        resumed = paused.reanchor(WALL0 + timedelta(seconds=100), paused=False)
        assert resumed.clock_version == 3
        assert resumed.sim_at(WALL0 + timedelta(seconds=101)) == SIM0 + timedelta(seconds=20)

    def test_invalid_anchor(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            Anchor(SIM0, WALL0, 0, False, 1)
        with pytest.raises(ValueError, match="aware"):
            Anchor(SIM0.replace(tzinfo=None), WALL0, 1, False, 1)


class TestSimClock:
    def test_now_before_anchor(self) -> None:
        clock = SimClock(ManualWallClock(WALL0))
        assert not clock.known
        assert clock.try_now() is None
        with pytest.raises(ClockNotSetError):
            clock.now()

    def test_now_follows_wall_clock(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        wall.advance(1.5)
        assert clock.now() == SIM0 + timedelta(seconds=15)

    async def test_timer_fires_at_its_simulated_time(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(10))
        fired: list[datetime] = []
        clock.call_at(SIM0 + timedelta(seconds=50), lambda: fired.append(clock.now()))
        await settle()
        wall.advance(4.9)
        await settle()
        assert fired == []
        wall.advance(0.1)
        await settle()
        assert fired == [SIM0 + timedelta(seconds=50)]

    async def test_timer_rearms_on_speed_change(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(1))
        timer = clock.call_at(SIM0 + timedelta(seconds=60), lambda: None)
        await settle()
        wall.advance(30)  # 30 s simulated have passed at 1x
        clock.set_anchor(clock.anchor.reanchor(wall.now(), speed=30))  # type: ignore[union-attr]
        await settle()
        wall.advance(0.9)  # 27 s simulated at 30x: not yet
        await settle()
        assert not timer.done
        wall.advance(0.1)  # 30 s simulated: due
        await settle()
        assert timer.done

    async def test_pause_freezes_timers(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(10))
        timer = clock.call_at(SIM0 + timedelta(seconds=20), lambda: None)
        await settle()
        wall.advance(1)  # 10 s simulated
        clock.set_anchor(clock.anchor.reanchor(wall.now(), paused=True))  # type: ignore[union-attr]
        await settle()
        wall.advance(3600)
        await settle()
        assert not timer.done
        assert clock.now() == SIM0 + timedelta(seconds=10)
        clock.set_anchor(clock.anchor.reanchor(wall.now(), paused=False))  # type: ignore[union-attr]
        await settle()
        wall.advance(1)
        await settle()
        assert timer.done

    async def test_timer_waits_for_first_anchor(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        timer = clock.call_at(SIM0 + timedelta(seconds=10), lambda: None)
        await settle()
        assert not timer.done
        clock.set_anchor(anchor(10))
        await settle()
        wall.advance(1)
        await settle()
        assert timer.done

    async def test_past_target_returns_at_once(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        await asyncio.wait_for(clock.sleep_until(SIM0 - timedelta(seconds=1)), timeout=1)

    async def test_cancelled_timer_never_fires(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(10))
        fired: list[int] = []
        timer = clock.call_at(SIM0 + timedelta(seconds=10), lambda: fired.append(1))
        await settle()
        timer.cancel()
        wall.advance(10)
        await settle()
        assert fired == []
        assert wall.sleepers == 0

    async def test_async_callback_and_wait(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(10))
        fired: list[int] = []

        async def callback() -> None:
            fired.append(1)

        timer = clock.call_at(SIM0 + timedelta(seconds=10), callback)
        await settle()
        wall.advance(1)
        await asyncio.wait_for(timer.wait(), timeout=1)
        assert fired == [1]

    async def test_max_wait_rechecks(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=1)
        clock.set_anchor(anchor(1))
        timer = clock.call_at(SIM0 + timedelta(seconds=3), lambda: None)
        for _ in range(3):
            await settle()
            wall.advance(1)
        await settle()
        assert timer.done

    def test_anchor_listener(self) -> None:
        clock = SimClock(ManualWallClock(WALL0))
        seen: list[int] = []
        clock.on_anchor(lambda a: seen.append(a.clock_version))
        clock.set_anchor(anchor(version=4))
        assert seen == [4]


class TestWaitEvent:
    async def test_returns_when_the_event_is_set(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        waiter = asyncio.ensure_future(clock.wait_event(event, SIM0 + timedelta(seconds=100)))
        await settle()
        assert not waiter.done()
        event.set()
        await settle()
        assert waiter.result() is True

    async def test_returns_false_at_the_simulated_deadline(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        waiter = asyncio.ensure_future(clock.wait_event(event, SIM0 + timedelta(seconds=30)))
        await settle()
        wall.advance(2.9)
        await settle()
        assert not waiter.done()
        wall.advance(0.1)
        await settle()
        assert waiter.result() is False
        assert wall.sleepers == 0

    async def test_already_set_and_no_deadline(self) -> None:
        clock = SimClock(ManualWallClock(WALL0))
        event = asyncio.Event()
        event.set()
        assert await clock.wait_event(event) is True
