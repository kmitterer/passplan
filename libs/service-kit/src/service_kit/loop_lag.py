"""Event-loop lag: a warning when the loop was blocked (#27).

A task sleeps ``INTERVAL_S`` and measures how late it wakes, in real time. A wake more
than ``THRESHOLD_S`` late means nothing ran on the loop for that long (a blocking call,
heavy work in an ``async`` function, or the whole process held up), so it logs
``event-loop-lag`` at ``warn``. CPU throttling alone holds a process up to about 100 ms,
which stays below the threshold.

To tell the causes apart (#44), the line says how much of the late wake was spent in the
garbage collector (``details.gc_ms``, and the oldest generation collected,
``details.gc_generation``) and how long the container's CPU cgroup was throttled meanwhile
(``details.throttled_ms``, where the cgroup's ``cpu.stat`` is readable).
"""

from __future__ import annotations

import asyncio
import gc
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from service_kit import actions

log = logging.getLogger(__name__)

INTERVAL_S = 0.1
THRESHOLD_S = 0.25
CPU_STAT_FILES = (Path("/sys/fs/cgroup/cpu.stat"), Path("/sys/fs/cgroup/cpu/cpu.stat"))
"""cgroup v2, then v1. v2 counts ``throttled_usec``, v1 ``throttled_time`` (ns)."""


class GcMeter:
    """Real time spent in the garbage collector, from ``gc.callbacks``."""

    def __init__(self) -> None:
        self.total_s = 0.0
        self.oldest = -1
        """The oldest generation collected since :meth:`reset_oldest`."""
        self._started = 0.0

    def __call__(self, phase: str, info: dict[str, Any]) -> None:
        if phase == "start":
            self._started = time.perf_counter()
        else:
            self.total_s += time.perf_counter() - self._started
            self.oldest = max(self.oldest, int(info.get("generation", -1)))

    def reset_oldest(self) -> None:
        self.oldest = -1


def throttled_s(files: tuple[Path, ...] = CPU_STAT_FILES) -> float | None:
    """The container's total CPU throttling in seconds, or ``None`` if unreadable."""
    for path in files:
        try:
            text = path.read_text()
        except OSError:
            continue
        fields = dict(line.split(maxsplit=1) for line in text.splitlines() if " " in line)
        if "throttled_usec" in fields:
            return int(fields["throttled_usec"]) / 1e6
        if "throttled_time" in fields:
            return int(fields["throttled_time"]) / 1e9
    return None


async def watch_loop_lag(
    *,
    interval_s: float = INTERVAL_S,
    threshold_s: float = THRESHOLD_S,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Run until cancelled; log each wake more than ``threshold_s`` late."""
    meter = GcMeter()
    gc.callbacks.append(meter)
    readable = throttled_s() is not None
    try:
        while True:
            before = monotonic()
            gc_before = meter.total_s
            meter.reset_oldest()
            throttled_before = throttled_s() if readable else None
            await asyncio.sleep(interval_s)
            lag = monotonic() - before - interval_s
            if lag > threshold_s:
                details: dict[str, Any] = {
                    "gc_ms": round((meter.total_s - gc_before) * 1000, 1),
                    "gc_generation": meter.oldest,
                }
                throttled_after = throttled_s() if readable else None
                if throttled_before is not None and throttled_after is not None:
                    details["throttled_ms"] = round((throttled_after - throttled_before) * 1000, 1)
                log.warning(
                    "Event loop was blocked",
                    extra={
                        "event.action": actions.EVENT_LOOP_LAG,
                        "event.outcome": "unknown",
                        "event.duration": int(lag * 1e9),
                        "details": details,
                    },
                )
    finally:
        gc.callbacks.remove(meter)
