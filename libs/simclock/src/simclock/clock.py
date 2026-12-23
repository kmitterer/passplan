"""Simulated time and timers in simulated time (design.md §3).

An anchor takes effect at its ``wall_anchor``: one received earlier waits, pending, and the
current anchor stays in effect until then; one received at or after it (late, the first
one, or one read again after a restart) takes effect at once. ``now()``, ``anchor`` and the
timers all follow the anchor in effect.

A timer becomes a real-time delay computed from the anchor in effect, capped at the next
pending switch. Every waiting timer wakes when an anchor arrives or takes effect and
computes its delay again. While paused, timers don't fire.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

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
        self._pending: list[Anchor] = []
        """Anchors received before their ``wall_anchor``, in ``wall_anchor`` order."""
        self._changed = asyncio.Event()
        self._max_wait_s = max_wait_s
        self._listeners: list[Callable[[Anchor], None]] = []

    @property
    def wall(self) -> WallClock:
        """The real-time clock this clock reads."""
        return self._wall

    @property
    def anchor(self) -> Anchor | None:
        """The anchor in effect, or ``None`` until the first one arrives."""
        return self._in_effect()

    @property
    def pending(self) -> Anchor | None:
        """The latest anchor received that hasn't taken effect yet, if any."""
        self._in_effect()
        return self._pending[-1] if self._pending else None

    @property
    def known(self) -> bool:
        """True once an anchor has arrived."""
        return self._anchor is not None

    def set_anchor(self, anchor: Anchor) -> None:
        """Receive an anchor: it takes effect at its ``wall_anchor``, at once if that has
        passed or no anchor is in effect yet. Wakes every timer to re-arm."""
        if self._anchor is None or anchor.wall_anchor <= self._wall.now():
            self._anchor = anchor
            self._pending = []
        else:
            # A newer change replaces pending ones that would take effect after it.
            self._pending = [a for a in self._pending if a.wall_anchor < anchor.wall_anchor]
            self._pending.append(anchor)
        self._wake()
        for listener in list(self._listeners):
            listener(anchor)

    def on_anchor(self, listener: Callable[[Anchor], None]) -> None:
        """Call ``listener`` with every anchor received (before it takes effect)."""
        self._listeners.append(listener)

    def now(self) -> datetime:
        """Current simulated time. Raises :class:`ClockNotSetError` before the first anchor."""
        anchor = self._in_effect()
        if anchor is None:
            raise ClockNotSetError("no clock anchor yet")
        return anchor.sim_at(self._wall.now())

    def try_now(self) -> datetime | None:
        """Current simulated time, or ``None`` before the first anchor."""
        anchor = self._in_effect()
        return None if anchor is None else anchor.sim_at(self._wall.now())

    def _in_effect(self) -> Anchor | None:
        """The anchor in effect now: pending anchors whose ``wall_anchor`` has come take
        over, the latest last."""
        if self._pending:
            now = self._wall.now()
            due = [a for a in self._pending if a.wall_anchor <= now]
            if due:
                self._anchor = due[-1]
                self._pending = self._pending[len(due) :]
        return self._anchor

    def _until_switch(self) -> float | None:
        """Real seconds until the next pending anchor takes effect, if any."""
        if not self._pending:
            return None
        return max((self._pending[0].wall_anchor - self._wall.now()).total_seconds(), 0.0)

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    async def wait_known(self) -> None:
        """Wait for the first anchor."""
        while self._anchor is None:
            await self._changed.wait()

    async def sleep_until(self, target: datetime) -> None:
        """Wait until simulated time reaches ``target``. Returns at once if it has."""
        while True:
            changed = self._changed
            anchor = self._in_effect()
            switch = self._until_switch()
            if anchor is not None and anchor.paused and anchor.sim_at(self._wall.now()) >= target:
                return  # paused at or after the target: it has come (a paused scenario start)
            if anchor is None or anchor.paused:
                if switch is None:
                    await changed.wait()
                else:
                    await self._wait_change_or(changed, switch)
                continue
            delay = anchor.wall_delay(target, self._wall.now())
            if delay is None:  # pragma: no cover - paused is handled above
                continue
            if delay <= 0:
                return
            wait = min(delay, self._max_wait_s)
            if switch is not None:
                wait = min(wait, switch)  # re-arm against the new anchor when it takes effect
            await self._wait_change_or(changed, wait)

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
            await _cancel_all(waiters)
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
            await _cancel_all((change, sleep))


async def _cancel_all(helpers: Iterable[asyncio.Future[Any]]) -> None:
    """Cancel the helper futures of a wait, then wait until every one of them has ended, on
    every exit path. Their own ``CancelledError`` is expected; a cancellation of the waiting
    task itself, arriving before or meanwhile, is re-raised once they have all ended. So
    cancelling a waiter always ends it, and it leaves no helper pending (issue #43: stopping
    at the first helper left the others to be destroyed pending)."""
    helpers = list(helpers)
    running = [helper for helper in helpers if not helper.done()]
    for helper in running:
        helper.cancel()
    task = asyncio.current_task()
    before = task.cancelling() if task is not None else 0
    interrupted = False
    for helper in running:
        while not helper.done():
            try:
                await helper
            except asyncio.CancelledError:
                interrupted = interrupted or not helper.done()
    for helper in helpers:
        if not helper.cancelled():
            helper.exception()  # retrieved, so it isn't reported as never retrieved
    if interrupted or (task is not None and task.cancelling() > before):
        raise asyncio.CancelledError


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
