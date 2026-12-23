"""Event-loop lag: a warning when the loop was blocked (#27).

A task sleeps ``INTERVAL_S`` and measures how late it wakes, in real time. A wake more
than ``THRESHOLD_S`` late means nothing ran on the loop for that long (a blocking call,
heavy work in an ``async`` function, or the whole process held up), so it logs
``event-loop-lag`` at ``warn``. CPU throttling alone holds a process up to about 100 ms,
which stays below the threshold.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from service_kit import actions

log = logging.getLogger(__name__)

INTERVAL_S = 0.1
THRESHOLD_S = 0.25


async def watch_loop_lag(
    *,
    interval_s: float = INTERVAL_S,
    threshold_s: float = THRESHOLD_S,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Run until cancelled; log each wake more than ``threshold_s`` late."""
    while True:
        before = monotonic()
        await asyncio.sleep(interval_s)
        lag = monotonic() - before - interval_s
        if lag > threshold_s:
            log.warning(
                "Event loop was blocked",
                extra={
                    "event.action": actions.EVENT_LOOP_LAG,
                    "event.outcome": "unknown",
                    "event.duration": int(lag * 1e9),
                },
            )
