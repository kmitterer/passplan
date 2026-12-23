from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from simclock import (
    CHANGE_DELAY_S,
    Anchor,
    ClockNotSetError,
    ManualWallClock,
    SimClock,
    SimTimer,
)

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
    def test_reanchor_with_a_delay_continues_from_the_effective_moment(self) -> None:
        a = anchor(10)
        new = a.reanchor(WALL0 + timedelta(seconds=1), speed=30, delay_s=CHANGE_DELAY_S)
        assert new.wall_anchor == WALL0 + timedelta(seconds=1.25)
        assert new.sim_epoch == SIM0 + timedelta(seconds=12.5)
        assert (new.speed, new.clock_version) == (30, 2)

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
        b = a.reanchor(wall, speed=30)
        assert b.sim_epoch == SIM0 + timedelta(seconds=60)
        assert b.wall_anchor == wall
        assert (b.speed, b.paused, b.clock_version) == (30, False, 2)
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


def done(timer: SimTimer) -> bool:
    return timer.done


def pending(clock: SimClock) -> Anchor | None:
    """``clock.pending``, read through a call so mypy doesn't narrow it between reads."""
    return clock.pending


class TestDeferredChange:
    """A change takes effect at its wall_anchor, 250 ms after it is made (design.md §3)."""

    @staticmethod
    def change(clock: SimClock, wall: ManualWallClock, **kwargs: object) -> Anchor:
        current = clock.pending or clock.anchor
        assert current is not None
        return current.reanchor(wall.now(), delay_s=CHANGE_DELAY_S, **kwargs)  # type: ignore[arg-type]

    async def test_received_early_it_waits_for_its_wall_anchor(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(1))
        wall.advance(10)
        new = self.change(clock, wall, speed=30)
        wall.advance(0.05)  # delivered 50 ms after the change
        clock.set_anchor(new)
        assert clock.anchor == anchor(1)  # GET /v1/clock shows the old speed
        assert pending(clock) == new
        wall.advance(0.1)
        assert clock.now() == SIM0 + timedelta(seconds=10.15)
        wall.advance(0.1)  # the switch instant
        assert clock.now() == SIM0 + timedelta(seconds=10.25)
        assert clock.anchor == new
        assert pending(clock) is None
        wall.advance(1)
        assert clock.now() == SIM0 + timedelta(seconds=40.25)

    async def test_received_late_it_takes_effect_at_once(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(1))
        wall.advance(10)
        new = self.change(clock, wall, speed=30)
        wall.advance(0.3)  # 50 ms after its wall_anchor
        clock.set_anchor(new)
        assert clock.anchor == new
        assert pending(clock) is None
        assert clock.now() == SIM0 + timedelta(seconds=10.25 + 0.05 * 30)

    async def test_every_follower_switches_at_the_same_instant(self) -> None:
        wall = ManualWallClock(WALL0)
        early, late = SimClock(wall), SimClock(wall)
        for follower in (early, late):
            follower.set_anchor(anchor(60))
        new = self.change(early, wall, speed=1)
        wall.advance(0.01)
        early.set_anchor(new)
        wall.advance(0.08)
        late.set_anchor(new)
        for step in (0.1, 0.06, 0.5):
            wall.advance(step)
            assert early.now() == late.now()

    async def test_pause_and_resume_take_effect_at_their_wall_anchor(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(10))
        timer = clock.call_at(SIM0 + timedelta(seconds=20), lambda: None)
        await settle()
        wall.advance(1)
        paused = self.change(clock, wall, paused=True)
        clock.set_anchor(paused)
        await settle()
        assert not clock.anchor.paused  # type: ignore[union-attr]
        wall.advance(0.25)
        await settle()
        assert clock.anchor == paused
        assert clock.now() == SIM0 + timedelta(seconds=12.5)
        wall.advance(3600)
        await settle()
        assert not timer.done
        assert clock.now() == SIM0 + timedelta(seconds=12.5)
        resumed = self.change(clock, wall, paused=False)
        clock.set_anchor(resumed)
        wall.advance(0.2)
        await settle()
        assert clock.now() == SIM0 + timedelta(seconds=12.5)  # still paused
        wall.advance(0.05)
        await settle()
        assert clock.anchor == resumed
        wall.advance(0.749)  # 7.49 s simulated after resuming: not yet
        await settle()
        assert not done(timer)
        wall.advance(0.001)
        await settle()
        assert done(timer)
        assert clock.now() == SIM0 + timedelta(seconds=20)

    async def test_a_timer_spanning_the_switch_fires_at_its_simulated_time(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall, max_wait_s=100)
        clock.set_anchor(anchor(1))
        fired: list[datetime] = []
        target = SIM0 + timedelta(seconds=60.25)
        clock.call_at(target, lambda: fired.append(clock.now()))
        await settle()
        wall.advance(30)
        clock.set_anchor(self.change(clock, wall, speed=30))
        await settle()
        wall.advance(0.25)  # 30.25 s simulated: the switch, not due
        await settle()
        assert fired == []
        wall.advance(0.999)  # 29.97 s simulated at 30x: not yet
        await settle()
        assert fired == []
        wall.advance(0.001)
        await settle()
        assert fired == [target]

    async def test_a_newer_change_replaces_a_later_pending_one(self) -> None:
        wall = ManualWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        first = self.change(clock, wall, speed=20)
        clock.set_anchor(first)
        wall.advance(0.1)
        second = self.change(clock, wall, speed=30)
        clock.set_anchor(second)
        assert pending(clock) == second
        wall.advance(0.2)  # first's moment: it takes effect
        assert clock.anchor == first
        wall.advance(0.1)
        assert clock.anchor == second
        assert (
            clock.now()
            == second.sim_at(wall.now())
            == first.sim_at(second.wall_anchor) + (timedelta(seconds=0.05 * 30))
        )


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


class SlowToCancelWallClock(ManualWallClock):
    """A wall clock whose sleep, once cancelled, ends only when ``release`` is set: it holds
    a waiter in the step where it cancels and awaits its helper futures."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self.cancelling = asyncio.Event()
        self.release = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        try:
            await super().sleep(seconds)
        except asyncio.CancelledError:
            self.cancelling.set()
            await self.release.wait()
            raise


class TestPausedSleep:
    async def test_a_target_already_reached_returns_while_paused(self) -> None:
        """A scenario that starts paused: what is due at its start runs (TC-67)."""
        clock = SimClock(ManualWallClock(WALL0))
        clock.set_anchor(anchor(10, paused=True))
        await asyncio.wait_for(clock.sleep_until(SIM0), 0.1)
        await asyncio.wait_for(clock.sleep_until(SIM0 - timedelta(seconds=1)), 0.1)
        later = asyncio.ensure_future(clock.sleep_until(SIM0 + timedelta(seconds=1)))
        await settle()
        assert not later.done()  # paused before the target: it waits
        later.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await later


class TestCancellingAWaiter:
    """D-16: a waiter cancelled while it cleans up its helper futures still ends cancelled."""

    async def _held_in_cleanup(self, start: Callable[[SimClock, asyncio.Event], Any]) -> None:
        wall = SlowToCancelWallClock(WALL0)
        clock = SimClock(wall)
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        waiter = asyncio.ensure_future(start(clock, event))
        await settle()
        event.set()  # the wait ends; the cleanup cancels the wall sleep, which lingers
        clock.set_anchor(anchor(10, version=2))
        await asyncio.wait_for(wall.cancelling.wait(), 1)
        waiter.cancel()
        wall.release.set()
        await settle()
        assert waiter.cancelled()

    async def test_wait_event_ends_when_cancelled_during_its_cleanup(self) -> None:
        await self._held_in_cleanup(
            lambda clock, event: clock.wait_event(event, SIM0 + timedelta(seconds=100))
        )

    async def test_sleep_until_ends_when_cancelled_during_its_cleanup(self) -> None:
        async def sleeper(clock: SimClock, event: asyncio.Event) -> None:
            await clock.sleep_until(SIM0 + timedelta(seconds=100))

        await self._held_in_cleanup(sleeper)

    async def test_a_helper_cancelled_on_its_own_is_not_an_error(self) -> None:
        clock = SimClock(ManualWallClock(WALL0))
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        waiter = asyncio.ensure_future(clock.wait_event(event, SIM0 + timedelta(seconds=100)))
        await settle()
        event.set()
        await settle()
        assert waiter.result() is True


def others() -> set[asyncio.Task[Any]]:
    """The tasks still pending besides the test's own."""
    return {task for task in asyncio.all_tasks() if task is not asyncio.current_task()}


class TestNoHelperLeftPending:
    """Issue #43: a waiter cancelled while it waits cancels and awaits every helper task, so
    none is left pending to be destroyed later ("Task was destroyed but it is pending!")."""

    async def _cancelled_while_waiting(
        self, start: Callable[[SimClock, asyncio.Event], Any]
    ) -> None:
        loop = asyncio.get_running_loop()
        loop.set_debug(True)
        clock = SimClock(ManualWallClock(WALL0))
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        before = others()
        waiter = asyncio.ensure_future(start(clock, event))
        await settle()
        assert len(others() - before) > 1  # the waiter and its helpers
        waiter.cancel()
        await settle()
        assert waiter.cancelled()
        assert others() - before == set()

    async def test_wait_event_with_a_deadline(self) -> None:
        await self._cancelled_while_waiting(
            lambda clock, event: clock.wait_event(event, SIM0 + timedelta(seconds=100))
        )

    async def test_wait_event_without_a_deadline(self) -> None:
        await self._cancelled_while_waiting(lambda clock, event: clock.wait_event(event))

    async def test_sleep_until(self) -> None:
        async def sleeper(clock: SimClock, event: asyncio.Event) -> None:
            await clock.sleep_until(SIM0 + timedelta(seconds=100))

        await self._cancelled_while_waiting(sleeper)

    async def test_wait_event_that_ends(self) -> None:
        clock = SimClock(ManualWallClock(WALL0))
        clock.set_anchor(anchor(10))
        event = asyncio.Event()
        before = others()
        waiter = asyncio.ensure_future(clock.wait_event(event, SIM0 + timedelta(seconds=100)))
        await settle()
        event.set()
        await settle()
        assert waiter.result() is True
        assert others() - before == set()
