"""TC-50 (REQ-702): the clock is set to 1x, 10x and 60x, then paused. Every application agrees
on the simulated time to within 50 ms (real). Nothing starts while the clock is paused.

How agreement is measured. Each application's `GET /v1/clock` (design.md §3) is read with
the host clock around the request. The application read its clock somewhere between
sending and receiving, so its reading is placed at the midpoint, with an uncertainty of
± rtt/2. Comparing two applications converts both to "simulated time at the same host
instant" with the known speed; a disagreement of d simulated seconds at speed s is d/s
real seconds. The allowance is 50 ms plus both half round trips plus the 1 ms rounding of
the RFC 3339 times. This comparison doesn't depend on the host clock agreeing with the
Docker VM's clock, because only differences between applications are used.

A second test checks every application against the anchor event itself
(`sim_now = sim_epoch + (wall_now - wall_anchor) * speed`). That compares the host clock with
`wall_anchor`, which sim-clock took from the Docker VM's clock, so (design.md §3) the offset
common to all applications (their median) is reported, not failed; each application must be
within 50 ms of that common offset. While paused every application shows exactly `sim_epoch`.

In increment 1 nothing can be started, so "nothing starts while paused" is checked as
"simulated time does not move while paused".
"""

from __future__ import annotations

import statistics
import time

import httpx
import pytest

from support import clock, config
from support import http as web

pytestmark = [pytest.mark.tc("TC-50"), pytest.mark.req("REQ-702")]

SPEEDS = [1, 10, 60]
TOLERANCE_REAL_S = 0.050  # TC-50
ROUNDING_SIM_S = 0.001  # times carry milliseconds (design.md §2.4)
PROPAGATION_S = 10.0  # bound on waiting for every application to take a new anchor
RATE_INTERVAL_S = 2.0


@pytest.fixture
def clients(stack_ready: None):
    cs = {app: web.client(app) for app in config.APPS}
    try:
        yield cs
    finally:
        for c in cs.values():
            c.close()


def _set_clock(speed: float, paused: bool) -> None:
    resp = clock.put_clock(speed, paused)
    assert resp.is_success, f"PUT /v1/clock speed={speed} paused={paused}: HTTP {resp.status_code}"


def _wait_for_everyone(
    clients: dict[str, httpx.Client], speed: float, paused: bool
) -> dict[str, clock.ClockSample]:
    """Wait until sim-clock shows the new setting and every application shows the same
    clock_version, speed and paused. Returns the last views."""
    deadline = time.monotonic() + PROPAGATION_S
    views: dict[str, clock.ClockSample] = {}
    while time.monotonic() < deadline:
        views = {app: clock.get_clock(c, app) for app, c in clients.items()}
        ref = views["sim-clock"]
        if (
            ref.speed == speed
            and ref.paused == paused
            and all(
                v.clock_version == ref.clock_version and v.speed == speed and v.paused == paused
                for v in views.values()
            )
        ):
            return views
        time.sleep(0.1)
    summary = {a: (v.clock_version, v.speed, v.paused) for a, v in views.items()}
    pytest.fail(
        f"not every application took speed={speed} paused={paused} within {PROPAGATION_S} s "
        f"(clock_version, speed, paused): {summary}"
    )


def _sample_all(clients: dict[str, httpx.Client]) -> dict[str, clock.ClockSample]:
    return {app: clock.best_sample(c, app) for app, c in clients.items()}


def _offset_real(s: clock.ClockSample, speed: float) -> float:
    """Where this application's clock is, in real seconds, relative to an ideal clock at
    `speed` started at host time 0. Only differences between applications mean anything."""
    return s.sim_time / speed - s.wall_mid


def _allowance(a: clock.ClockSample, b: clock.ClockSample, speed: float) -> float:
    return TOLERANCE_REAL_S + (a.rtt + b.rtt) / 2 + 2 * ROUNDING_SIM_S / speed


def _check_agreement(samples: dict[str, clock.ClockSample], speed: float) -> list[str]:
    problems = []
    apps = list(samples)
    for i, a in enumerate(apps):
        for b in apps[i + 1 :]:
            sa, sb = samples[a], samples[b]
            diff = abs(_offset_real(sa, speed) - _offset_real(sb, speed))
            allowed = _allowance(sa, sb, speed)
            if diff > allowed:
                problems.append(
                    f"{a} vs {b}: {diff * 1000:.1f} ms real apart (allowed {allowed * 1000:.1f}: "
                    f"{a}={sa.sim_time_text} rtt {sa.rtt * 1000:.1f} ms, "
                    f"{b}={sb.sim_time_text} rtt {sb.rtt * 1000:.1f} ms)"
                )
    return problems


def _check_formats(samples: dict[str, clock.ClockSample]) -> list[str]:
    return [
        f"{app}: sim_time {s.sim_time_text!r} is not RFC 3339 UTC with Z and milliseconds"
        for app, s in samples.items()
        if not clock.RFC3339_MS_Z.match(s.sim_time_text)
    ]


@pytest.mark.parametrize("speed", SPEEDS)
def test_tc50_applications_agree_at_speed(
    speed: int, clients: dict[str, httpx.Client], restore_clock, report: list[str]
) -> None:
    _set_clock(speed, paused=False)
    _wait_for_everyone(clients, speed, paused=False)

    first = _sample_all(clients)
    time.sleep(RATE_INTERVAL_S)
    second = _sample_all(clients)

    problems = _check_formats(first)
    problems += [f"first round: {p}" for p in _check_agreement(first, speed)]
    problems += [f"second round: {p}" for p in _check_agreement(second, speed)]

    # Each clock runs at `speed`: over the interval, simulated advance / speed matches the
    # real advance.
    for app in config.APPS:
        a, b = first[app], second[app]
        real = b.wall_mid - a.wall_mid
        from_sim = (b.sim_time - a.sim_time) / speed
        allowed = TOLERANCE_REAL_S + (a.rtt + b.rtt) / 2 + 2 * ROUNDING_SIM_S / speed
        if abs(from_sim - real) > allowed:
            problems.append(
                f"{app}: advanced {b.sim_time - a.sim_time:.3f} s simulated in {real:.3f} s real "
                f"at {speed}x (expected {real * speed:.3f} s)"
            )

    spread = max(_offset_real(s, speed) for s in first.values()) - min(
        _offset_real(s, speed) for s in first.values()
    )
    worst_rtt = max(s.rtt for s in first.values())
    report.append(
        f"TC-50 {speed}x: spread between applications {spread * 1000:.1f} ms real "
        f"(largest rtt {worst_rtt * 1000:.1f} ms)"
    )
    assert not problems, "\n".join(problems)


def test_tc50_paused_clock_stands_still_and_agrees(
    clients: dict[str, httpx.Client], restore_clock, report: list[str]
) -> None:
    # Pause from the fastest speed, so that any application still running would drift most.
    _set_clock(config.MAX_SPEED, paused=False)
    _wait_for_everyone(clients, config.MAX_SPEED, paused=False)
    _set_clock(config.MAX_SPEED, paused=True)
    views = _wait_for_everyone(clients, config.MAX_SPEED, paused=True)
    version = views["sim-clock"].clock_version

    first = _sample_all(clients)
    time.sleep(RATE_INTERVAL_S)
    second = _sample_all(clients)

    problems = _check_formats(first)
    ref = first["sim-clock"].sim_time
    for app in config.APPS:
        if abs(first[app].sim_time - ref) > ROUNDING_SIM_S:
            problems.append(
                f"{app} shows {first[app].sim_time_text} while paused; sim-clock shows "
                f"{first['sim-clock'].sim_time_text}"
            )
        if second[app].sim_time != first[app].sim_time:
            problems.append(
                f"{app}: simulated time moved while paused, {first[app].sim_time_text} -> "
                f"{second[app].sim_time_text} in {RATE_INTERVAL_S} s real"
            )
        if not second[app].paused or second[app].clock_version != version:
            problems.append(
                f"{app}: clock changed while paused (paused={second[app].paused}, "
                f"clock_version {version} -> {second[app].clock_version})"
            )
    report.append(f"TC-50 paused: every application at {first['sim-clock'].sim_time_text}")
    assert not problems, "\n".join(problems)


def test_tc50_every_application_follows_the_published_anchor(
    clients: dict[str, httpx.Client], restore_clock, report: list[str]
) -> None:
    """Each application's sim_time matches the latest `sim-clock.clock.set.v1` anchor on
    `sim-clock.clock.v1` (design.md §3 formula), at 1x, 10x, 60x and paused."""
    problems: list[str] = []
    for speed, paused in [(s, False) for s in SPEEDS] + [(config.MAX_SPEED, True)]:
        _set_clock(speed, paused)
        version = _wait_for_everyone(clients, speed, paused)["sim-clock"].clock_version

        def matches(
            a: clock.Anchor | None,
            speed: float = speed,
            paused: bool = paused,
            version: int = version,
        ) -> bool:
            return (
                a is not None
                and a.speed == speed
                and a.paused == paused
                and a.clock_version == version
            )

        anchor = None
        deadline = time.monotonic() + PROPAGATION_S
        while time.monotonic() < deadline:
            anchor, _event = clock.latest_anchor()
            if matches(anchor):
                break
            time.sleep(0.2)
        if anchor is None or not matches(anchor):
            problems.append(
                f"{speed}x paused={paused}: no `{config.CLOCK_EVENT_TYPE}` with this speed, "
                f"pause state and clock_version {version} on {config.CLOCK_TOPIC} within "
                f"{PROPAGATION_S} s (latest: "
                + (
                    "none"
                    if anchor is None
                    else f"speed {anchor.speed}, paused {anchor.paused}, "
                    f"clock_version {anchor.clock_version}"
                )
                + ")"
            )
            continue
        for field in ("sim_epoch", "wall_anchor"):
            if not clock.RFC3339_MS_Z.match(str(anchor.raw_data.get(field))):
                problems.append(f"anchor {field} is not RFC 3339 UTC with Z and milliseconds")

        samples = _sample_all(clients)
        if paused:
            for app, s in samples.items():
                if abs(s.sim_time - anchor.sim_epoch) > ROUNDING_SIM_S:
                    problems.append(
                        f"paused: {app} shows {s.sim_time_text}, anchor sim_epoch is "
                        f"{anchor.raw_data['sim_epoch']}"
                    )
            continue
        devs = {
            app: (s.sim_time - anchor.expected_sim(s.wall_mid)) / speed
            for app, s in samples.items()
        }
        common = statistics.median(devs.values())
        report.append(
            f"TC-50 anchor {speed}x: offset common to all applications {common * 1000:.1f} ms "
            f"real (host clock vs Docker VM clock, if all applications are right)"
        )
        for app, dev in devs.items():
            allowed = TOLERANCE_REAL_S + samples[app].rtt / 2 + ROUNDING_SIM_S / speed
            if abs(dev - common) > allowed:
                problems.append(
                    f"{speed}x: {app} is {dev * 1000:+.1f} ms real from the anchor, "
                    f"{(dev - common) * 1000:+.1f} ms from the offset common to all "
                    f"applications ({common * 1000:+.1f} ms); allowed {allowed * 1000:.1f}"
                )
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("bad_speed", [61, 60.5, 600, 0, -1])
def test_tc50_put_clock_refuses_speed_out_of_range(
    bad_speed: float, clients: dict[str, httpx.Client], restore_clock
) -> None:
    """design.md §3: PUT /v1/clock accepts 0 < s <= 60 and refuses anything else with 422.
    Errors are RFC 9457 problem+json (§2.3). A refused request changes nothing."""
    before = {app: clock.get_clock(c, app) for app, c in clients.items()}
    resp = clock.put_clock(bad_speed, paused=False)
    assert resp.status_code == 422, (
        f"PUT /v1/clock speed={bad_speed}: expected 422, got HTTP {resp.status_code}"
    )
    assert resp.headers.get("content-type", "").startswith("application/problem+json"), (
        f"refusal is not application/problem+json: {resp.headers.get('content-type')}"
    )
    time.sleep(1.0)
    after = {app: clock.get_clock(c, app) for app, c in clients.items()}
    changed = {
        app: (before[app].clock_version, after[app].clock_version, after[app].speed)
        for app in config.APPS
        if after[app].clock_version != before[app].clock_version
        or after[app].speed != before[app].speed
    }
    assert not changed, f"a refused PUT changed the clock (version before, after, speed): {changed}"


@pytest.mark.parametrize("unknown", ["pasued", "sped", "note"])
def test_tc50_put_clock_refuses_unknown_body_field(
    unknown: str, clients: dict[str, httpx.Client], restore_clock
) -> None:
    """design.md §2.4: HTTP request bodies refuse unknown fields with 422, so a mistyped field
    is never silently dropped. The body otherwise repeats the current clock, so the only thing
    wrong with it is the unknown field. Errors are problem+json; a refused request changes
    nothing."""
    before = {app: clock.get_clock(c, app) for app, c in clients.items()}
    current = before["sim-clock"]
    value = (not current.paused) if unknown == "pasued" else 1.0
    resp = clock.put_clock(current.speed, current.paused, extra={unknown: value})
    assert resp.status_code == 422, (
        f"PUT /v1/clock with unknown field {unknown!r}: expected 422, got HTTP {resp.status_code}"
    )
    assert resp.headers.get("content-type", "").startswith("application/problem+json"), (
        f"refusal is not application/problem+json: {resp.headers.get('content-type')}"
    )
    time.sleep(1.0)
    after = {app: clock.get_clock(c, app) for app, c in clients.items()}
    changed = {
        app: (before[app].clock_version, after[app].clock_version)
        for app in config.APPS
        if after[app].clock_version != before[app].clock_version
        or after[app].speed != before[app].speed
        or after[app].paused != before[app].paused
    }
    assert not changed, f"a refused PUT changed the clock (version before, after): {changed}"
