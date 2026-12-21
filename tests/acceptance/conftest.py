"""Acceptance tests for passplan (docs/test-cases.md), run against the Docker Compose stack.

They drive the stack only from outside (docs/test-cases.md §1): HTTP on the 127.0.0.1 host
ports, Kafka on its external listener and the docker compose CLI. Every test carries
`@pytest.mark.tc("TC-nn")` and `@pytest.mark.req("REQ-nnn")` (docs/design.md §12).
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from support import clock, config
from support import http as web

_TC = re.compile(r"^TC-\d{2}$")
_REQ = re.compile(r"^REQ-\d{3}$")

_REPORT: list[str] = []


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Every test must name its test case and requirements (design.md §12)."""
    bad: list[str] = []
    for item in items:
        tcs = [m.args for m in item.iter_markers("tc")]
        reqs = [m.args for m in item.iter_markers("req")]
        tc_ok = len(tcs) == 1 and len(tcs[0]) == 1 and _TC.match(tcs[0][0])
        req_ok = bool(reqs) and all(args and all(_REQ.match(a) for a in args) for args in reqs)
        if not (tc_ok and req_ok):
            bad.append(item.nodeid)
    if bad:
        raise pytest.UsageError("tests without valid tc/req markers: " + ", ".join(bad))


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    if _REPORT:
        terminalreporter.section("passplan acceptance report")
        for line in _REPORT:
            terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def report() -> list[str]:
    """Lines printed at the end of the run (TC-49 memory and image sizes, measured values)."""
    return _REPORT


@pytest.fixture(scope="session")
def stack_ready() -> None:
    """The stack must be up and every application ready before a test starts."""
    statuses = web.wait_until_ready(config.APPS)
    if not web.all_ready(statuses):
        pytest.fail(f"stack not ready within {config.READY_WAIT_S:.0f} s: /readyz {statuses}")


@pytest.fixture
def restore_clock(stack_ready: None) -> Iterator[tuple[float, bool]]:
    """Remember sim-clock's speed and pause state and put them back afterwards."""
    with web.client("sim-clock") as c:
        before = clock.get_clock(c, "sim-clock")
    try:
        yield before.speed, before.paused
    finally:
        resp = clock.put_clock(before.speed, before.paused)
        assert resp.is_success, f"could not restore the clock: HTTP {resp.status_code}"
