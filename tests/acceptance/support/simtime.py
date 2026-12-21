"""Simulated time from sim-clock's GET /v1/clock (design.md §3), and the time format of
design.md §2.4 (RFC 3339 UTC with Z and milliseconds)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from support import clock, config
from support import http as web

# test-cases.md §1: times are simulated, with a tolerance of 2 s.
TOLERANCE_SIM_S = 2.0


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def fmt(dt: datetime) -> str:
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now() -> datetime:
    """sim-clock's simulated time now."""
    with web.client("sim-clock") as c:
        return parse(clock.get_clock(c, "sim-clock").sim_time_text)


def now_text() -> str:
    return fmt(now())


def state() -> clock.ClockSample:
    with web.client("sim-clock") as c:
        return clock.get_clock(c, "sim-clock")


def set_speed(speed: float, paused: bool = False) -> None:
    resp = clock.put_clock(speed, paused)
    assert resp.is_success, f"PUT /v1/clock speed={speed}: HTTP {resp.status_code}"


def run_until(target: datetime, max_real_s: float, fast: float = config.MAX_SPEED) -> None:
    """Run the clock at `fast` until 2 simulated minutes before `target`, then at 10x (the
    speed test-cases.md §1 assumes) until `target`. Fails if that would take longer than
    `max_real_s` (real). The caller restores the clock (fixture `restore_clock`)."""
    current = now()
    if current >= target:
        return
    approach = target - timedelta(seconds=120)
    real_needed = max((approach - current).total_seconds(), 0) / fast + 120 / 10
    if real_needed > max_real_s:
        raise AssertionError(
            f"reaching {fmt(target)} from {fmt(current)} needs about {real_needed:.0f} s real "
            f"at {fast}x, more than the {max_real_s:.0f} s this test may take"
        )
    deadline = time.monotonic() + max_real_s + 30
    if current < approach:
        set_speed(fast)
        while now() < approach:
            if time.monotonic() > deadline:
                raise AssertionError(f"simulated time did not reach {fmt(approach)} in time")
            time.sleep(0.5)
    set_speed(10)
    while now() < target:
        if time.monotonic() > deadline:
            raise AssertionError(f"simulated time did not reach {fmt(target)} in time")
        time.sleep(0.2)
