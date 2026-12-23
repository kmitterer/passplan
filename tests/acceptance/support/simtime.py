"""Simulated time from sim-clock's GET /v1/clock (design.md §3), and the time format of
design.md §2.4 (RFC 3339 UTC with Z and milliseconds)."""

from __future__ import annotations

import threading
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


# design.md §3: a change takes effect 250 ms (real) after it is made.
CHANGE_DELAY_REAL_S = 0.25
# A bound on waiting for sim-clock's GET /v1/clock to show a change, never a tolerance.
CHANGE_WAIT_REAL_S = 5.0


def set_speed(speed: float, paused: bool = False) -> None:
    """PUT /v1/clock, then wait until the change has taken effect (design.md §3: 250 ms
    later, every application at the same instant): at least 250 ms after the request was
    sent, and until sim-clock's GET /v1/clock shows the new speed, pause state and the
    clock_version the PUT returned. So whatever a test measures after this call runs at the
    new setting. A running speed above config.MAX_TEST_SPEED is lowered to it (D-34: tests
    never run the clock faster; tests parametrized by speed list only speeds within it). A
    paused clock may be set to any speed the API accepts, since it doesn't run."""
    if not paused:
        speed = config.capped(speed)
    sent = time.monotonic()
    resp = clock.put_clock(speed, paused)
    assert resp.is_success, f"PUT /v1/clock speed={speed}: HTTP {resp.status_code}"
    version = clock.response_version(resp)
    remaining = sent + CHANGE_DELAY_REAL_S - time.monotonic()
    if remaining > 0:
        time.sleep(remaining)
    deadline = time.monotonic() + CHANGE_WAIT_REAL_S
    with web.client("sim-clock") as c:
        while True:
            view = clock.get_clock(c, "sim-clock")
            if (
                view.speed == speed
                and view.paused == paused
                and (version is None or view.clock_version >= version)
            ):
                return
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"PUT /v1/clock speed={speed} paused={paused} (clock_version {version}) had "
                    f"not taken effect {CHANGE_DELAY_REAL_S + CHANGE_WAIT_REAL_S:.2f} s later: "
                    f"sim-clock shows speed {view.speed}, paused {view.paused}, "
                    f"clock_version {view.clock_version}"
                )
            time.sleep(0.01)


def run_until(target: datetime, max_real_s: float, fast: float = config.MAX_TEST_SPEED) -> None:
    """Run the clock at `fast` (at most config.MAX_TEST_SPEED) until 2 simulated minutes
    before `target`, then at 10x (the speed test-cases.md §1 assumes) until `target`. Fails if
    that would take longer than `max_real_s` (real). The caller restores the clock (fixture
    `restore_clock`)."""
    fast = config.capped(fast)
    current = now()
    if current >= target:
        return
    approach = target - timedelta(seconds=120)
    real_needed = max((approach - current).total_seconds(), 0) / fast + 120 / config.TEST_SPEED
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
    set_speed(config.TEST_SPEED)
    while now() < target:
        if time.monotonic() > deadline:
            raise AssertionError(f"simulated time did not reach {fmt(target)} in time")
        time.sleep(0.2)


# How far (simulated) advance_to may run the clock unless told otherwise: the 600 s real it
# allowed at 30x, kept as a simulated reach now that tests run at 10x at most (D-34).
ADVANCE_REACH_SIM_S = 5 * 3600.0


def advance_to(target: datetime, then_speed: float, max_real_s: float | None = None) -> None:
    """Run the clock at config.MAX_TEST_SPEED (D-34: 10x) until `target`, then set
    `then_speed`. Does nothing but set the speed if `target` has passed. Fails if that would
    take longer than `max_real_s` (real; by default ADVANCE_REACH_SIM_S at that speed). The
    caller restores the clock (`restore_clock`)."""
    current = now()
    fast = config.MAX_TEST_SPEED
    if max_real_s is None:
        max_real_s = ADVANCE_REACH_SIM_S / fast
    if current < target:
        need = (target - current).total_seconds() / fast
        if need > max_real_s:
            raise AssertionError(
                f"reaching {fmt(target)} from {fmt(current)} needs {need:.0f} s real at "
                f"{fast:g}x, more than the {max_real_s:.0f} s allowed"
            )
        set_speed(fast)
        deadline = time.monotonic() + need + 30
        while True:
            left = (target - now()).total_seconds()
            if left <= 0:
                break
            if time.monotonic() > deadline:
                raise AssertionError(f"simulated time did not reach {fmt(target)} in time")
            time.sleep(min(0.5, max(left / fast / 2, 0.02)))
    set_speed(then_speed)


def wait_until(target: datetime, max_real_s: float) -> None:
    """Wait, at whatever speed the clock runs, until simulated time reaches `target`."""
    deadline = time.monotonic() + max_real_s
    while now() < target:
        if time.monotonic() > deadline:
            raise AssertionError(f"simulated time did not reach {fmt(target)} in time")
        time.sleep(0.02)


def real_s(sim_s: float, slowest: float | None = None) -> float:
    """Real seconds that `sim_s` simulated seconds take at the slowest speed in use (the
    current speed if not given), plus 10 s for messages: a bound on waiting, never a
    tolerance."""
    speed = slowest if slowest is not None else state().speed
    return sim_s / max(speed, 0.001) + 10.0


class SpeedCycle:
    """Changes the clock speed in a fixed cycle while it is active, at moments that have
    nothing to do with what the test is doing ("arbitrary", but repeatable: test-cases.md §1
    allows random values only in TC-62). Never above config.MAX_TEST_SPEED (D-34)."""

    def __init__(self, speeds: list[float], period_real_s: float = 1.3) -> None:
        assert all(0 < s <= config.MAX_TEST_SPEED for s in speeds), (
            f"speed cycle {speeds} goes above {config.MAX_TEST_SPEED:g}x (D-34)"
        )
        self.speeds = speeds
        self.period = period_real_s
        self.changes = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._error: BaseException | None = None

    @property
    def slowest(self) -> float:
        return min(self.speeds)

    def __enter__(self) -> SpeedCycle:
        set_speed(self.speeds[0])
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        if self._error is not None and exc[0] is None:
            raise AssertionError(f"changing the clock speed failed: {self._error!r}")

    def _run(self) -> None:
        i = 0
        try:
            while not self._stop.wait(self.period):
                i = (i + 1) % len(self.speeds)
                set_speed(self.speeds[i])
                self.changes += 1
        except BaseException as exc:  # reported in __exit__
            self._error = exc


def sim_to_real(sim_s: float) -> float:
    """Real seconds that `sim_s` simulated seconds take at the current speed."""
    return sim_s / max(state().speed, 0.001)
