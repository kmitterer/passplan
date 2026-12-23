"""Health, readiness, metrics, problem+json and shutdown behaviour of the shared app."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from pydantic import BaseModel
from service_kit import ServiceRuntime, Settings, build_app
from service_kit.bodies import RequestBody, lenient_body_models
from service_kit.problem import ProblemError
from service_kit.server import GracefulServer
from simclock import Anchor

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


class Switch:
    """A component whose readiness the test controls."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.up = True
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def check(self) -> bool:
        return self.up


router = APIRouter()


@router.get("/v1/things/{thing_id}")
async def get_thing(thing_id: str) -> dict[str, str]:
    if thing_id == "boom":
        raise RuntimeError("unexpected")
    if thing_id == "gone":
        raise ProblemError(404, "thing-not-found", "No such thing")
    return {"thing_id": thing_id}


def make_app() -> tuple[FastAPI, ServiceRuntime, Switch]:
    settings = Settings(service_name="test-service", readiness_interval_s=0.02)
    runtime = ServiceRuntime(settings)
    kafka = runtime.add(Switch("kafka"))
    app = build_app(runtime, title="test", routers=[router])
    return app, runtime, kafka


@pytest.fixture
def setup() -> Iterator[tuple[TestClient, ServiceRuntime, Switch]]:
    app, runtime, kafka = make_app()
    with TestClient(app) as client:
        yield client, runtime, kafka


def set_clock(runtime: ServiceRuntime) -> None:
    runtime.clock.set_anchor(
        Anchor(datetime(2027, 1, 4, tzinfo=UTC), runtime.clock.wall.now(), 10, False, 1)
    )


def wait_ready(client: TestClient, expected: int) -> None:
    for _ in range(200):
        if client.get("/readyz").status_code == expected:
            return
        asyncio.run(asyncio.sleep(0.01))
    raise AssertionError(f"/readyz never returned {expected}")


@pytest.mark.req("REQ-901")
@pytest.mark.req("REQ-902")
def test_ready_only_with_dependencies_and_clock(
    setup: tuple[TestClient, ServiceRuntime, Switch],
) -> None:
    client, runtime, kafka = setup
    wait_ready(client, 503)  # no clock yet
    set_clock(runtime)
    wait_ready(client, 200)
    assert client.get("/readyz").json() == {
        "status": "ready",
        "checks": {"kafka": True, "clock": True},
    }
    kafka.up = False
    wait_ready(client, 503)
    body = client.get("/readyz").json()
    assert body["checks"]["kafka"] is False
    assert client.get("/healthz").status_code == 200  # liveness doesn't check dependencies
    kafka.up = True
    wait_ready(client, 200)


@pytest.mark.req("REQ-903")
def test_shutdown_turns_readyz_503_but_keeps_serving(
    setup: tuple[TestClient, ServiceRuntime, Switch],
) -> None:
    client, runtime, _ = setup
    set_clock(runtime)
    wait_ready(client, 200)
    runtime.begin_shutdown()
    ready = client.get("/readyz")
    assert ready.status_code == 503
    assert ready.headers["content-type"] == "application/problem+json"
    assert ready.json()["checks"]["shutdown"] is False
    assert client.get("/healthz").status_code == 200
    assert client.get("/metrics").status_code == 200
    # During the drain period callers are still served (design.md §10.1).
    assert client.get("/v1/things/a").status_code == 200


@pytest.mark.req("REQ-903")
def test_signal_marks_not_ready_and_exits_cleanly() -> None:
    app, runtime, _ = make_app()
    server = GracefulServer(uvicorn.Config(app), runtime)
    server.handle_exit(signal.SIGTERM, None)
    assert runtime.shutting_down
    assert server.should_exit
    assert not server.force_exit
    server.handle_exit(signal.SIGTERM, None)  # a second signal skips the drain
    assert server.force_exit


@pytest.mark.req("REQ-904")
def test_red_metrics_by_route_template(setup: tuple[TestClient, ServiceRuntime, Switch]) -> None:
    client, _, _ = setup
    template = "/v1/things/{thing_id}"

    def count(route: str, status: str, name: str = "http_requests_total") -> float:
        labels = {"method": "GET", "route": route, "status": status}
        return REGISTRY.get_sample_value(name, labels) or 0.0

    before = (count(template, "200"), count(template, "404"), count("<unmatched>", "404"))
    duration_before = count(template, "200", "http_request_duration_seconds_count")
    for thing in ("a", "b", "c"):
        assert client.get(f"/v1/things/{thing}").status_code == 200
    assert client.get("/v1/things/gone").status_code == 404
    client.get("/nope/1")
    client.get("/nope/2")
    after = (count(template, "200"), count(template, "404"), count("<unmatched>", "404"))
    assert [a - b for a, b in zip(after, before, strict=True)] == [3, 1, 2]
    assert count(template, "200", "http_request_duration_seconds_count") - duration_before == 3
    metrics = client.get("/metrics").text
    assert 'route="/nope/1"' not in metrics  # unknown paths share one label
    assert 'route="/v1/things/a"' not in metrics


def test_problem_json_errors(setup: tuple[TestClient, ServiceRuntime, Switch]) -> None:
    client, _, _ = setup
    gone = client.get("/v1/things/gone")
    assert gone.headers["content-type"] == "application/problem+json"
    assert gone.json() == {
        "type": "urn:passplan:problem:thing-not-found",
        "title": "Not Found",
        "status": 404,
        "detail": "No such thing",
    }
    boom = client.get("/v1/things/boom")
    assert boom.status_code == 500
    assert boom.headers["content-type"] == "application/problem+json"
    assert "unexpected" not in boom.text  # no internals in the response


@pytest.mark.req("REQ-905")
def test_access_log_and_quiet_probes(
    setup: tuple[TestClient, ServiceRuntime, Switch], caplog: pytest.LogCaptureFixture
) -> None:
    client, _, _ = setup
    caplog.set_level(logging.INFO, logger="service_kit.http")
    client.get("/healthz")
    client.get("/metrics")
    client.get("/v1/things/a", headers={"traceparent": TRACEPARENT})
    handled = [r for r in caplog.records if r.name == "service_kit.http"]
    assert [getattr(r, "url.path") for r in handled] == ["/v1/things/a"]
    assert getattr(handled[0], "http.response.status_code") == 200
    assert getattr(handled[0], "event.duration") > 0


def test_unhandled_error_logged_once(
    setup: tuple[TestClient, ServiceRuntime, Switch], caplog: pytest.LogCaptureFixture
) -> None:
    client, _, _ = setup
    caplog.set_level(logging.INFO)
    client.get("/v1/things/boom")
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].exc_info is not None


def test_components_start_and_stop() -> None:
    app, _, kafka = make_app()
    with TestClient(app):
        assert kafka.started
    assert kafka.stopped


class StrictBody(RequestBody):
    name: str


class LenientBody(BaseModel):
    name: str


lenient_app = FastAPI()


@lenient_app.post("/strict")
async def post_strict(body: StrictBody) -> None: ...


@lenient_app.post("/lenient")
async def post_lenient(body: LenientBody) -> None: ...


def test_lenient_request_bodies_are_found() -> None:
    assert lenient_body_models(lenient_app) == ["POST /lenient: LenientBody"]
