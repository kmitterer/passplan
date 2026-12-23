"""Supporting checks (not test cases) of design.md §3: a clock change takes effect 250 ms
(real) after it is made (#17).

For every anchor after the first, sim-clock sets `wall_anchor` to now + 250 ms and
`sim_epoch` to the simulated time at that moment by the current anchor. Every application
keeps the current anchor until `wall_anchor` and then switches, all at the same instant.
`PUT /v1/clock` returns the new anchor; `GET /v1/clock` shows the old speed until it takes
effect.

For 1x -> 10x, 10x -> 1x, a pause at 10x and a resume at 10x (D-34: tests run at 1x to
10x; the cap is config.MAX_TEST_SPEED):

- The PUT returns the new anchor (`sim_epoch`, `wall_anchor`, `speed`, `paused`,
  `clock_version`).
- Continuity: the old anchor (the latest one on the topic before the PUT) gives `sim_epoch`
  at `wall_anchor`. This compares two of sim-clock's own times, so the host clock is not
  involved.
- The delay: `sim_epoch` is the simulated time 250 ms after sim-clock handled the PUT. The
  host knows only that the PUT was handled between sending it and receiving the answer, and
  reads sim-clock's simulated time once just before, so the delay must fall in a window
  that those times give. The allowance is TC-50's 50 ms, the only real-time clock tolerance
  the spec has, plus the 1 ms rounding of the times.
- Before the change takes effect (a read that ended less than 250 ms after the PUT was
  sent): sim-clock and command-control show the old speed and pause state.
- Once it has taken effect (reads begun 250 ms after the answer to the PUT arrived): every
  application at once shows the new speed, pause state and clock_version, and any two
  agree as TC-50 requires (within 50 ms real; while paused, the same frozen time). Reading
  all of them at once, with no waiting, is what checks that they switched at the same
  instant: at 10x an application 200 ms late is 2 s (simulated) off.

A PUT that asks for the speed and pause state already in the latest anchor changes
nothing: it returns that anchor and publishes nothing, so every application keeps its
clock_version.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from support import clock, config, simtime
from support import http as web

pytestmark = [pytest.mark.spec("design §3"), pytest.mark.req("REQ-702")]

DELAY_REAL_S = simtime.CHANGE_DELAY_REAL_S
ANCHOR_FIELDS = ("sim_epoch", "wall_anchor", "speed", "paused", "clock_version")
EARLY_APPS = ("sim-clock", "command-control")

# (from speed, from paused) -> (to speed, to paused)
_TOP = config.MAX_TEST_SPEED
CHANGES = [
    pytest.param((1.0, False), (_TOP, False), id=f"1x-to-{_TOP:g}x"),
    pytest.param((_TOP, False), (1.0, False), id=f"{_TOP:g}x-to-1x"),
    pytest.param((_TOP, False), (_TOP, True), id=f"pause-at-{_TOP:g}x"),
    pytest.param((_TOP, True), (_TOP, False), id=f"resume-at-{_TOP:g}x"),
]


@pytest.fixture
def clients(stack_ready: None):
    cs = {app: web.client(app) for app in config.APPS}
    try:
        yield cs
    finally:
        for c in cs.values():
            c.close()


def _anchor_from(body: Any) -> tuple[clock.Anchor | None, list[str]]:
    if not isinstance(body, dict):
        return None, [f"PUT /v1/clock returned {type(body).__name__}, not the new anchor"]
    missing = [f for f in ANCHOR_FIELDS if f not in body]
    if missing:
        return None, [
            f"PUT /v1/clock did not return the new anchor (design.md §3): missing {missing}, "
            f"got fields {sorted(body)}"
        ]
    problems = [
        f"PUT /v1/clock anchor {f} {body[f]!r} is not RFC 3339 UTC with Z and milliseconds"
        for f in ("sim_epoch", "wall_anchor")
        if not clock.RFC3339_MS_Z.match(str(body[f]))
    ]
    if problems:
        return None, problems
    return (
        clock.Anchor(
            sim_epoch=clock.parse_time(body["sim_epoch"]),
            wall_anchor=clock.parse_time(body["wall_anchor"]),
            speed=float(body["speed"]),
            paused=bool(body["paused"]),
            clock_version=int(body["clock_version"]),
            raw_data=body,
        ),
        [],
    )


@pytest.mark.parametrize(("before", "after"), CHANGES)
def test_spec_a_clock_change_takes_effect_250_ms_later_everywhere_at_once(
    before: tuple[float, bool],
    after: tuple[float, bool],
    clients: dict[str, httpx.Client],
    restore_clock: tuple[float, bool],
    report: list[str],
) -> None:
    old_speed, old_paused = before
    new_speed, new_paused = after
    simtime.set_speed(old_speed, old_paused)  # returns once it has taken effect
    old_anchor, _ = clock.latest_anchor()
    assert old_anchor is not None, f"no anchor on {config.CLOCK_TOPIC}"
    old_version = clock.get_clock(clients["sim-clock"], "sim-clock").clock_version
    problems: list[str] = []
    if old_anchor.clock_version != old_version:
        problems.append(
            f"latest anchor on {config.CLOCK_TOPIC} has clock_version "
            f"{old_anchor.clock_version}, sim-clock shows {old_version}"
        )

    # The change, framed by host times.
    s0 = clock.get_clock(clients["sim-clock"], "sim-clock")
    sent = time.time()
    resp = clock.put_clock(new_speed, new_paused)
    received_mono, received = time.monotonic(), time.time()
    assert resp.is_success, f"PUT /v1/clock: HTTP {resp.status_code}"

    # Before it takes effect: read at once, judge only reads that ended in time.
    early = [clock.get_clock(clients[app], app) for app in EARLY_APPS]
    judged = [s for s in early if s.wall_received < sent + DELAY_REAL_S]
    if not judged:
        problems.append(
            f"no GET /v1/clock ended within {DELAY_REAL_S * 1000:.0f} ms of the PUT, so the "
            "old view could not be checked"
        )
    for s in judged:
        if (s.speed, s.paused) != (old_speed, old_paused):
            problems.append(
                f"{s.app} showed speed {s.speed} paused {s.paused} "
                f"{(s.wall_received - sent) * 1000:.0f} ms after the PUT was sent; until the "
                f"change takes effect it shows the old speed {old_speed} paused {old_paused}"
            )

    # Once it has taken effect: everyone at once, no waiting.
    time.sleep(max(0.0, received_mono + DELAY_REAL_S - time.monotonic()))
    first = {app: clock.get_clock(c, app) for app, c in clients.items()}

    anchor, anchor_problems = _anchor_from(resp.json())
    problems += anchor_problems
    version = anchor.clock_version if anchor else old_version + 1
    for app, s in first.items():
        if (s.speed, s.paused, s.clock_version) != (new_speed, new_paused, version):
            problems.append(
                f"{app}: {(s.wall_sent - received) * 1000:.0f} ms after the answer to the PUT "
                f"(the change takes effect {DELAY_REAL_S * 1000:.0f} ms after it is made) shows "
                f"speed {s.speed} paused {s.paused} clock_version {s.clock_version}, expected "
                f"{new_speed} {new_paused} {version}"
            )
    if new_paused:
        ref = first["sim-clock"]
        problems += [
            f"paused: {app} shows {s.sim_time_text}, sim-clock {ref.sim_time_text}"
            for app, s in first.items()
            if abs(s.sim_time - ref.sim_time) > clock.ROUNDING_SIM_S
        ]
    else:
        problems += [f"at the switch: {p}" for p in clock.agreement_problems(first, new_speed)]
        settled = {app: clock.best_sample(c, app) for app, c in clients.items()}
        problems += [f"after it: {p}" for p in clock.agreement_problems(settled, new_speed)]

    if anchor is not None:
        if (anchor.speed, anchor.paused) != (new_speed, new_paused):
            problems.append(
                f"PUT returned an anchor with speed {anchor.speed} paused {anchor.paused}, "
                f"expected {new_speed} {new_paused}"
            )
        if anchor.clock_version != old_version + 1:
            problems.append(
                f"PUT returned clock_version {anchor.clock_version}, expected {old_version + 1}"
            )
        # Continuity, in sim-clock's own times: four times rounded to the millisecond, two
        # of them wall times that the old speed multiplies.
        rounding = clock.ROUNDING_SIM_S * (2 + (0 if old_anchor.paused else 2 * old_anchor.speed))
        gap = anchor.sim_epoch - old_anchor.expected_sim(anchor.wall_anchor)
        if abs(gap) > rounding:
            problems.append(
                f"new sim_epoch {anchor.raw_data['sim_epoch']} is {gap:+.3f} s (simulated) from "
                f"where the old anchor puts {anchor.raw_data['wall_anchor']}"
            )
        # The delay, against the host's frame of the PUT.
        if old_paused:
            if abs(anchor.sim_epoch - s0.sim_time) > clock.ROUNDING_SIM_S:
                problems.append(
                    f"resumed from {s0.sim_time_text} but the new sim_epoch is "
                    f"{anchor.raw_data['sim_epoch']}"
                )
        else:
            delay = (anchor.sim_epoch - s0.sim_time) / old_speed
            low = sent - s0.wall_received + DELAY_REAL_S
            high = received - s0.wall_sent + DELAY_REAL_S
            slack = clock.AGREEMENT_REAL_S + 2 * clock.ROUNDING_SIM_S / old_speed
            report.append(
                f"clock change {old_speed:g}x paused={old_paused} -> {new_speed:g}x "
                f"paused={new_paused}: sim_epoch {delay * 1000:.0f} ms (real at {old_speed:g}x) "
                f"after sim-clock's time before the PUT; window {low * 1000:.0f} to "
                f"{high * 1000:.0f} ms"
            )
            if not low - slack <= delay <= high + slack:
                problems.append(
                    f"new sim_epoch is {delay * 1000:.0f} ms (real at {old_speed:g}x) after "
                    f"sim-clock's time just before the PUT; with the change taking effect "
                    f"{DELAY_REAL_S * 1000:.0f} ms after it is made it must be "
                    f"{low * 1000:.0f} to {high * 1000:.0f} ms (± {slack * 1000:.0f})"
                )
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("paused", [False, True], ids=["running", "paused"])
def test_spec_a_put_that_changes_nothing_returns_the_latest_anchor(
    paused: bool,
    clients: dict[str, httpx.Client],
    restore_clock: tuple[float, bool],
) -> None:
    """design.md §3: a PUT that asks for the speed and pause state already in the latest
    anchor changes nothing: it returns that anchor and publishes nothing."""
    simtime.set_speed(10, paused)
    latest, _ = clock.latest_anchor()
    assert latest is not None, f"no anchor on {config.CLOCK_TOPIC}"
    resp = clock.put_clock(10, paused)
    assert resp.is_success, f"PUT /v1/clock: HTTP {resp.status_code}"
    returned, problems = _anchor_from(resp.json())
    if returned is not None:
        for field in ANCHOR_FIELDS:
            if returned.raw_data[field] != latest.raw_data.get(field):
                problems.append(
                    f"PUT returned {field} {returned.raw_data[field]!r}, the latest anchor has "
                    f"{latest.raw_data.get(field)!r}"
                )
    time.sleep(1.0)
    after, _ = clock.latest_anchor()
    if after is None or after.raw_data != latest.raw_data:
        problems.append(
            f"a new anchor was published: {None if after is None else after.raw_data} "
            f"(the latest was {latest.raw_data})"
        )
    for app, c in clients.items():
        v = clock.get_clock(c, app)
        if v.clock_version != latest.clock_version:
            problems.append(
                f"{app} shows clock_version {v.clock_version}, the latest anchor has "
                f"{latest.clock_version}"
            )
    assert not problems, "\n".join(problems)
