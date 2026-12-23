"""TC-55 (REQ-904): after a few good and bad requests, `/metrics` shows rate, errors and
duration for each route.

design.md §9: Prometheus at `/metrics`, RED metrics for HTTP by route,
`http_requests_total` and `http_request_duration_seconds`. The label names aren't
specified; support/metrics.py accepts the usual ones (route/handler/path..., method,
status/status_code/code...). Rate and errors are read from `http_requests_total` (rate is
its increase over time; errors are its samples with a 4xx or 5xx status), duration from the
`http_request_duration_seconds` histogram. "By route" means the route template: an unknown
path must be counted, but must not appear as a label value of its own, or every typo would
create a new time series.

Counters are compared before and after the requests, and must have grown by at least the
number of requests sent (other clients may add to them, never take away).
"""

from __future__ import annotations

import uuid

import pytest

from support import clock, config, metrics
from support import http as web

pytestmark = [pytest.mark.tc("TC-55"), pytest.mark.req("REQ-904")]

REQUESTS = "http_requests_total"
DURATION = "http_request_duration_seconds"
GOOD = 5
BAD = 3


@pytest.mark.parametrize("app", config.APPS)
def test_tc55_metrics_per_route(app: str, stack_ready: None, report: list[str]) -> None:
    content_type, before = metrics.scrape(app)
    assert content_type.startswith("text/plain") or "openmetrics" in content_type, (
        f"/metrics content type {content_type!r} is not the Prometheus text format"
    )
    unknown_path = f"/v1/no-such-route-{uuid.uuid4().hex[:12]}"
    with web.client(app) as c:
        for _ in range(GOOD):
            assert c.get("/v1/clock").status_code == 200
        for _ in range(BAD):
            assert c.get(unknown_path).status_code == 404
    _, after = metrics.scrape(app)

    def delta(name: str, **labels: str) -> float:
        return metrics.select(after, name, **labels) - metrics.select(before, name, **labels)

    problems = []
    names = {s.name for s in after}
    for needed in (REQUESTS, f"{DURATION}_count", f"{DURATION}_sum", f"{DURATION}_bucket"):
        if needed not in names:
            problems.append(f"{app}: no {needed} in /metrics")
    if problems:
        pytest.fail("\n".join(problems))

    # Rate: the good requests are counted under their route, method and status.
    good = delta(REQUESTS, route="/v1/clock", method="GET", status="200")
    if good < GOOD:
        problems.append(
            f"{app}: {REQUESTS} for GET /v1/clock 200 grew by {good:.0f}, expected >= {GOOD} "
            f"(route label one of {metrics.ROUTE_LABELS}, status one of {metrics.STATUS_LABELS})"
        )
    # Errors: the bad requests are counted with their 4xx status.
    errors = delta(REQUESTS, method="GET", status="404")
    if errors < BAD:
        problems.append(
            f"{app}: {REQUESTS} with status 404 grew by {errors:.0f}, expected >= {BAD}"
        )
    if unknown_path in metrics.label_values(after):
        problems.append(f"{app}: the raw unknown path appears as a label value (not a route)")
    # Duration: a histogram per route.
    count = delta(f"{DURATION}_count", route="/v1/clock", method="GET")
    total = delta(f"{DURATION}_sum", route="/v1/clock", method="GET")
    if count < GOOD:
        problems.append(
            f"{app}: {DURATION}_count for GET /v1/clock grew by {count:.0f}, expected >= {GOOD}"
        )
    if not total > 0:
        problems.append(f"{app}: {DURATION}_sum for GET /v1/clock did not grow")
    report.append(
        f"TC-55 {app}: GET /v1/clock +{good:.0f} (200), 404 +{errors:.0f}, "
        f"duration count +{count:.0f}, sum +{total * 1000:.1f} ms"
    )
    assert not problems, "\n".join(problems)


def test_tc55_metrics_count_refused_clock_changes(restore_clock, report: list[str]) -> None:
    """sim-clock: an accepted and a refused `PUT /v1/clock` are both counted under the route,
    the refusal with its 4xx status."""
    speed, paused = restore_clock
    _, before = metrics.scrape("sim-clock")
    ok = clock.put_clock(speed, paused)
    refused = clock.put_clock(config.MAX_SPEED + 1, paused)
    _, after = metrics.scrape("sim-clock")
    assert ok.is_success, f"PUT /v1/clock with the current values: HTTP {ok.status_code}"
    assert refused.status_code == 422, (
        f"PUT speed {config.MAX_SPEED + 1}: HTTP {refused.status_code}"
    )

    def delta(name: str, **labels: str) -> float:
        return metrics.select(after, name, **labels) - metrics.select(before, name, **labels)

    accepted = delta(REQUESTS, route="/v1/clock", method="PUT", status=str(ok.status_code))
    rejected = delta(REQUESTS, route="/v1/clock", method="PUT", status=str(refused.status_code))
    count = delta(f"{DURATION}_count", route="/v1/clock", method="PUT")
    report.append(
        f"TC-55 sim-clock PUT /v1/clock: {ok.status_code} +{accepted:.0f}, "
        f"{refused.status_code} +{rejected:.0f}, duration count +{count:.0f}"
    )
    problems = []
    if accepted < 1:
        problems.append(f"accepted PUT /v1/clock not counted with status {ok.status_code}")
    if rejected < 1:
        problems.append(f"refused PUT /v1/clock not counted with status {refused.status_code}")
    if count < 2:
        problems.append(f"{DURATION}_count for PUT /v1/clock grew by {count:.0f}, expected >= 2")
    assert not problems, "\n".join(problems)
