"""TC-54 (REQ-903): SIGTERM during a request. The request completes, `/readyz` turns 503, and
the container exits with code 0 within its time limit.

The request. The walking skeleton has no slow route (design.md §2.3: `/healthz`, `/readyz`,
`/metrics`, `GET /v1/clock`, and sim-clock's `PUT /v1/clock`). So the request is made slow
from the client side: a `PUT /v1/clock` to sim-clock whose body is sent in two chunks,
the second 1.5 s (real) after the drain period ends. The server has the request's headers,
so the request is in flight when the server stops accepting connections; it completes only
if the server finishes in-flight requests before exiting. The body
repeats the current speed and pause state, so the clock doesn't change. The other
applications have no route that reads a body, so for them TC-54 checks what can be checked
without an in-flight request: `/readyz` turns 503 and the exit code is 0 in time.

The time limit is the service's `stop_grace_period` in the compose file (Docker's default,
10 s, if none is set): after it, `docker compose stop` would send SIGKILL. SIGTERM is sent
with `docker compose kill -s SIGTERM`, so Docker never escalates; the exit is watched with
`docker events`, which gives the exit code even if a restart policy starts the container
again at once.

design.md §10.1 (Shutdown): on SIGTERM `/readyz` turns 503 at once, the application keeps
serving for `SHUTDOWN_DRAIN_S` (default 3 s real), then stops accepting connections,
finishes the requests in flight and exits 0, all within `stop_grace_period` (20 s). New
requests during the drain are served, so their refusal is not tested.

`/readyz` turns 503: polled every 50 ms from SIGTERM until the container dies. At least one
503 must be seen, no 200 after the first 503, and the first answer after SIGTERM that isn't
200 must come within 1 s ("at once", allowing for the docker CLI delivering the signal).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx
import pytest

from support import clock, compose, config
from support import http as web

pytestmark = [pytest.mark.tc("TC-54"), pytest.mark.req("REQ-903"), pytest.mark.destructive]

READYZ_POLL_S = 0.05
DEFAULT_DRAIN_S = 3.0  # design.md §10.1
BODY_DELAY_AFTER_DRAIN_S = 1.5
NOT_READY_WITHIN_S = 1.0
EXTRA_WAIT_S = 5.0  # beyond the grace period, before the test gives up and kills


@dataclass
class ShutdownResult:
    readyz: list[tuple[float, int | None]] = field(default_factory=list)  # (s after SIGTERM, code)
    died: bool = False
    exit_code: int | None = None
    seconds_to_exit: float | None = None
    grace_s: float = 10.0

    @property
    def exit_time_text(self) -> str:
        return "-" if self.seconds_to_exit is None else f"{self.seconds_to_exit:.2f}"


def _readyz_problems(answers: list[tuple[float, int | None]]) -> list[str]:
    problems = []
    codes = [code for _, code in answers]
    first_not_ready = next((t for t, code in answers if code != 200), None)
    if first_not_ready is not None and first_not_ready > NOT_READY_WITHIN_S:
        problems.append(
            f"/readyz still 200 {first_not_ready:.2f} s after SIGTERM "
            f"(expected 503 within {NOT_READY_WITHIN_S} s)"
        )
    if 503 not in codes:
        problems.append(
            f"/readyz never returned 503 after SIGTERM (saw {sorted(set(map(str, codes)))})"
        )
    else:
        after = codes[codes.index(503) :]
        if 200 in after:
            problems.append("/readyz returned 200 again after it had returned 503")
    return problems


def _exit_problems(app: str, res: ShutdownResult) -> list[str]:
    if not res.died:
        return [f"{app} did not exit within {res.grace_s + EXTRA_WAIT_S:.1f} s of SIGTERM"]
    problems = []
    if res.exit_code != 0:
        problems.append(f"{app} exited with code {res.exit_code}, not 0")
    if res.seconds_to_exit is not None and res.seconds_to_exit > res.grace_s:
        problems.append(
            f"{app} took {res.seconds_to_exit:.1f} s to exit; grace period {res.grace_s:.1f} s"
        )
    return problems


@pytest.fixture
def bring_back(stack_ready: None) -> Iterator[list[str]]:
    """Whatever the test signalled is killed if still running, started again, and the stack
    must be ready before the next test."""
    services: list[str] = []
    try:
        yield services
    finally:
        for service in services:
            state = compose.ps().get(service)
            if state is None or state.state != "running":
                compose.start(service)
        if services:
            statuses = web.wait_until_ready(config.APPS, timeout=config.RECOVERY_S)
            assert web.all_ready(statuses), (
                f"stack not ready after restarting {services}: {statuses}"
            )


def _sigterm_and_watch(app: str, signalled: threading.Event | None = None) -> ShutdownResult:
    res = ShutdownResult(grace_s=compose.stop_grace_period_s(app))
    cid = compose.container_id(app)
    watcher = compose.DieWatcher(cid)
    try:
        sent_at = time.monotonic()
        compose.kill(app, "SIGTERM")
        if signalled is not None:
            signalled.set()
        deadline = sent_at + res.grace_s + EXTRA_WAIT_S
        with httpx.Client(base_url=config.base_url(app), timeout=0.5) as c:
            while not watcher.died.is_set() and time.monotonic() < deadline:
                try:
                    code: int | None = c.get("/readyz").status_code
                except httpx.HTTPError:
                    code = None
                res.readyz.append((time.monotonic() - sent_at, code))
                time.sleep(READYZ_POLL_S)
        event = watcher.wait(timeout=max(0.0, deadline - time.monotonic()))
        if event is not None:
            res.died = True
            res.exit_code = int(event.get("Actor", {}).get("Attributes", {}).get("exitCode", -1))
            if watcher.died_at_monotonic is not None:
                res.seconds_to_exit = watcher.died_at_monotonic - sent_at
        else:
            compose.kill(app, "SIGKILL")
    finally:
        watcher.close()
    return res


def test_tc54_sigterm_during_a_request(bring_back: list[str], report: list[str]) -> None:
    app = "sim-clock"
    drain_s = float(compose.service_env(app).get("SHUTDOWN_DRAIN_S", DEFAULT_DRAIN_S))
    with web.client(app) as c:
        current = clock.get_clock(c, app)
    body_head = b'{"speed": '
    body_tail = f'{current.speed}, "paused": {"true" if current.paused else "false"}}}'.encode()

    first_chunk_sent = threading.Event()
    signalled = threading.Event()
    outcome: dict[str, object] = {}

    def body() -> Iterator[bytes]:
        yield body_head
        first_chunk_sent.set()  # resumed: the first chunk has been written
        signalled.wait(timeout=30)
        time.sleep(drain_s + BODY_DELAY_AFTER_DRAIN_S)
        yield body_tail

    def request() -> None:
        try:
            with httpx.Client(base_url=config.base_url(app), timeout=30.0) as c:
                resp = c.put(
                    "/v1/clock", content=body(), headers={"content-type": "application/json"}
                )
                outcome["status"] = resp.status_code
        except httpx.HTTPError as exc:
            outcome["error"] = type(exc).__name__

    bring_back.append(app)
    thread = threading.Thread(target=request, daemon=True)
    thread.start()
    assert first_chunk_sent.wait(timeout=10), "the slow request never started"
    time.sleep(0.3)  # the server has read the headers and is waiting for the body
    res = _sigterm_and_watch(app, signalled)
    thread.join(timeout=res.grace_s + EXTRA_WAIT_S)

    report.append(
        f"TC-54 {app} with a request in flight: request -> "
        f"{outcome.get('status', outcome.get('error', 'no answer'))}, exit {res.exit_code} "
        f"after {res.exit_time_text} s "
        f"(grace {res.grace_s} s)"
    )
    problems = []
    status = outcome.get("status")
    if not (isinstance(status, int) and 200 <= status < 300):
        problems.append(
            "the in-flight request did not complete: "
            + (f"HTTP {status}" if status else f"{outcome.get('error', 'no answer')}")
        )
    problems += _readyz_problems(res.readyz)
    problems += _exit_problems(app, res)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("app", config.APPS)
def test_tc54_sigterm_reports_not_ready_and_exits_cleanly(
    app: str, bring_back: list[str], report: list[str]
) -> None:
    bring_back.append(app)
    res = _sigterm_and_watch(app)
    report.append(
        f"TC-54 {app}: exit {res.exit_code} after {res.exit_time_text} s (grace {res.grace_s} s)"
    )
    problems = _readyz_problems(res.readyz) + _exit_problems(app, res)
    assert not problems, "\n".join(problems)
