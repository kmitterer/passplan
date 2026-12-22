"""Simulated time and timers in simulated time (design.md §3).

A timer becomes a real-time delay computed from the current anchor. Every waiting timer
wakes when a new anchor arrives and computes its delay again, so a speed change or a pause
takes effect at once. While paused, timers don't fire.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from simclock.anchor import Anchor
from simclock.wall import SystemWallClock, WallClock


class ClockNotSetError(RuntimeError):
    """Simulated time isn't known yet: no anchor has arrived."""


class SimClock:
    """The local view of simulated time, driven by anchors from sim-clock.

    ``max_wait_s`` bounds each real-time wait, so a timer re-checks its delay at least that
    often even without a new anchor.
    """

    def __init__(self, wall: WallClock | None = None, *, max_wait_s: float = 5.0) -> None:
        self._wall: WallClock = wall or SystemWallClock()
        self._anchor: Anchor | None = None
        self._changed = asyncio.Event()
        self._max_wait_s = max_wait_s
        self._listeners: list[Callable[[Anchor], None]] = []

    @property
    def wall(self) -> WallClock:
        """The real-time clock this clock reads."""
        return self._wall

    @property
    def anchor(self) -> Anchor | None:
        """The current anchor, or ``None`` until the first one arrives."""
        return self._anchor

    @property
    def known(self) -> bool:
        """True once an anchor has arrived."""
        return self._anchor is not None

    def set_anchor(self, anchor: Anchor) -> None:
        """Apply a new anchor and re-arm every timer."""
        self._anchor = anchor
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()
        for listener in list(self._listeners):
            listener(anchor)

    def on_anchor(self, listener: Callable[[Anchor], None]) -> None:
        """Call ``listener`` with every new anchor."""
        self._listeners.append(listener)

    def now(self) -> datetime:
        """Current simulated time. Raises :class:`ClockNotSetError` before the first anchor."""
        anchor = self._anchor
        if anchor is None:
            raise ClockNotSetError("no clock anchor yet")
        return anchor.sim_at(self._wall.now())

    def try_now(self) -> datetime | None:
        """Current simulated time, or ``None`` before the first anchor."""
        anchor = self._anchor
        return None if anchor is None else anchor.sim_at(self._wall.now())

    async def wait_known(self) -> None:
        """Wait for the first anchor."""
        while self._anchor is None:
            await self._changed.wait()

    async def sleep_until(self, target: datetime) -> None:
        """Wait until simulated time reaches ``target``. Returns at once if it has."""
        while True:
            changed = self._changed
            anchor = self._anchor
            if anchor is None or anchor.paused:
                await changed.wait()
                continue
            delay = anchor.wall_delay(target, self._wall.now())
            if delay is None:  # pragma: no cover - paused is handled above
                continue
            if delay <= 0:
                return
            await self._wait_change_or(changed, min(delay, self._max_wait_s))

    async def sleep(self, sim_seconds: float) -> None:
        """Wait for ``sim_seconds`` of simulated time from now."""
        await self.sleep_until(self.now() + timedelta(seconds=sim_seconds))

    async def wait_event(self, event: asyncio.Event, until: datetime | None = None) -> bool:
        """Wait until ``event`` is set or simulated time reaches ``until`` (``None``: no limit).

        Returns whether the event is set.
        """
        if event.is_set():
            return True
        waiters: set[asyncio.Future[object]] = {asyncio.ensure_future(event.wait())}
        if until is not None:
            waiters.add(asyncio.ensure_future(self.sleep_until(until)))
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await waiter
        return event.is_set()

    def call_at(self, target: datetime, callback: Callable[[], Awaitable[None] | None]) -> SimTimer:
        """Run ``callback`` when simulated time reaches ``target``."""
        return SimTimer(self, target, callback)

    async def _wait_change_or(self, changed: asyncio.Event, seconds: float) -> None:
        change = asyncio.ensure_future(changed.wait())
        sleep = asyncio.ensure_future(self._wall.sleep(seconds))
        try:
            await asyncio.wait({change, sleep}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (change, sleep):
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task


class SimTimer:
    """A one-shot timer in simulated time. Cancel it with :meth:`cancel`."""

    def __init__(
        self,
        clock: SimClock,
        target: datetime,
        callback: Callable[[], Awaitable[None] | None],
    ) -> None:
        self.target = target
        self._clock = clock
        self._callback = callback
        self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        await self._clock.sleep_until(self.target)
        result = self._callback()
        if result is not None:
            await result

    def cancel(self) -> None:
        """Stop the timer if it hasn't fired."""
        self._task.cancel()

    @property
    def done(self) -> bool:
        """True once the callback has run or the timer was cancelled."""
        return self._task.done()

    async def wait(self) -> None:
        """Wait for the callback to finish."""
        await self._task
