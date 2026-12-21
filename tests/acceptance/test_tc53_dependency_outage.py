"""TC-53 (REQ-901, REQ-902): Kafka, then PostgreSQL, is stopped and started. `/healthz` stays
200. `/readyz` turns 503, then 200 again.

Which applications depend on what (design.md §8, §3, §10.1; see support/config.py):
every application reads the clock anchor from Kafka, so all eight must report not-ready
without Kafka; passplan-executive and passplan-administrator have PostgreSQL databases.
Applications that don't use PostgreSQL can still serve while it is down, so their
`/readyz` must stay 200 (REQ-902: "200 only when it can serve traffic, and 503 otherwise").

Waits are bounded: the outage must show within 60 s (real) and readiness must come back
within 90 s (real) of the dependency's container being started again. The dependency is
always started again in teardown.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest

from support import compose, config
from support import http as web

pytestmark = [
    pytest.mark.tc("TC-53"),
    pytest.mark.req("REQ-901", "REQ-902"),
    pytest.mark.destructive,
]

POLL_S = 0.5


@dataclass
class Observation:
    healthz_failures: list[str] = field(default_factory=list)
    not_ready_seen: set[str] = field(default_factory=set)
    ready_while_down: list[str] = field(default_factory=list)
    independent_not_ready: list[str] = field(default_factory=list)


def _poll(obs: Observation, dependents: list[str], phase: str) -> dict[str, int | None]:
    ready: dict[str, int | None] = {}
    for app in config.APPS:
        code = web.status(app, "/healthz")
        if code != 200:
            obs.healthz_failures.append(f"{phase}: {app} /healthz -> {code}")
        ready[app] = web.status(app, "/readyz")
        if app in dependents and ready[app] == 503:
            obs.not_ready_seen.add(app)
        if app not in dependents and ready[app] != 200:
            obs.independent_not_ready.append(f"{phase}: {app} /readyz -> {ready[app]}")
    return ready


@pytest.fixture
def restart_on_exit(stack_ready: None) -> Iterator[list[str]]:
    """Services listed by the test are started again in teardown, and the stack must be
    ready again before the next test."""
    stopped: list[str] = []
    try:
        yield stopped
    finally:
        for service in stopped:
            compose.start(service)
        if stopped:
            statuses = web.wait_until_ready(config.APPS, timeout=config.RECOVERY_S)
            assert web.all_ready(statuses), f"stack not ready after restoring {stopped}: {statuses}"


@pytest.mark.parametrize(
    ("dependency", "dependents"),
    [
        pytest.param(config.KAFKA_SERVICE, config.KAFKA_DEPENDENTS, id="kafka"),
        pytest.param(config.POSTGRES_SERVICE, config.POSTGRES_DEPENDENTS, id="postgres"),
    ],
)
def test_tc53_readiness_follows_dependency(
    dependency: str, dependents: list[str], restart_on_exit: list[str], report: list[str]
) -> None:
    obs = Observation()
    before = _poll(obs, dependents, "before")
    assert all(code == 200 for code in before.values()), f"not ready before the test: {before}"
    assert not obs.healthz_failures, obs.healthz_failures

    # Stop the dependency. Every dependent must report 503 within the bound.
    restart_on_exit.append(dependency)
    stopped_at = time.monotonic()
    compose.stop(dependency)
    deadline = stopped_at + config.OUTAGE_DETECT_S
    while time.monotonic() < deadline and obs.not_ready_seen != set(dependents):
        _poll(obs, dependents, f"{dependency} down")
        time.sleep(POLL_S)
    detected_after = time.monotonic() - stopped_at
    missing = sorted(set(dependents) - obs.not_ready_seen)

    # A few more polls while it is down: dependents must not claim to be ready.
    for _ in range(4):
        ready = _poll(obs, dependents, f"{dependency} down")
        obs.ready_while_down += [
            f"{app} /readyz 200 while {dependency} is down"
            for app in dependents
            if app in obs.not_ready_seen and ready[app] == 200
        ]
        time.sleep(POLL_S)

    # Start it again. Every application must be ready again within the bound.
    compose.start(dependency)
    started_at = time.monotonic()
    deadline = started_at + config.RECOVERY_S
    ready = {}
    while time.monotonic() < deadline:
        ready = _poll(obs, dependents, f"{dependency} restarted")
        if all(code == 200 for code in ready.values()):
            break
        time.sleep(POLL_S)
    recovered_after = time.monotonic() - started_at
    restart_on_exit.remove(dependency)

    report.append(
        f"TC-53 {dependency}: dependents not ready after {detected_after:.1f} s, "
        f"ready again {recovered_after:.1f} s after start"
    )
    problems = []
    if missing:
        problems.append(
            f"/readyz never turned 503 within {config.OUTAGE_DETECT_S:.0f} s of stopping "
            f"{dependency}: {missing}"
        )
    problems += obs.ready_while_down
    problems += obs.healthz_failures
    problems += obs.independent_not_ready
    not_back = {app: code for app, code in ready.items() if code != 200}
    if not_back:
        problems.append(
            f"not ready {config.RECOVERY_S:.0f} s after {dependency} started: {not_back}"
        )
    assert not problems, "\n".join(problems)
