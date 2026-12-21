"""Test helpers for applications. Needs the workspace dev dependencies (httpx)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from simclock import Anchor

from service_kit.bodies import lenient_body_models
from service_kit.runtime import ServiceRuntime
from service_kit.settings import Settings

UNREACHABLE = "127.0.0.1:1"
"""Nothing listens here: every dependency is down."""


def offline_settings(service_name: str, *, use_postgres: bool = False) -> Settings:
    """Settings whose Kafka, Redis and PostgreSQL are unreachable."""
    environ = {
        "KAFKA_BOOTSTRAP_SERVERS": UNREACHABLE,
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": "1",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": "1",
        "READINESS_INTERVAL_S": "0.05",
    }
    return Settings.from_env(service_name, use_postgres=use_postgres, environ=environ)


def smoke_check(
    create_app: Callable[[Settings], FastAPI], service_name: str, **kwargs: bool
) -> None:
    """The endpoints every application serves, with its dependencies down (REQ-901 to 904)."""
    app = create_app(offline_settings(service_name, **kwargs))
    runtime: ServiceRuntime = app.state.runtime
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}

        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.headers["content-type"] == "application/problem+json"

        clock = client.get("/v1/clock")
        assert clock.status_code == 503
        assert clock.json()["type"] == "urn:passplan:problem:clock-unknown"

        runtime.clock.set_anchor(
            Anchor(
                sim_epoch=datetime(2027, 1, 4, tzinfo=UTC),
                wall_anchor=runtime.clock.wall.now(),
                speed=10,
                paused=True,
                clock_version=7,
            )
        )
        assert client.get("/v1/clock").json() == {
            "sim_time": "2027-01-04T00:00:00.000Z",
            "speed": 10.0,
            "paused": True,
            "clock_version": 7,
        }
        # Dependencies are still down, so the clock alone doesn't make it ready.
        assert client.get("/readyz").status_code == 503

        missing = client.get("/no/such/path")
        assert missing.status_code == 404
        assert missing.headers["content-type"] == "application/problem+json"

        # HTTP request bodies refuse unknown fields (design.md §2.4).
        assert lenient_body_models(app) == []

        openapi = client.get("/openapi.json").json()
        for path in ("/healthz", "/readyz", "/metrics", "/v1/clock"):
            assert path in openapi["paths"], path

        metrics = client.get("/metrics").text
        assert 'http_requests_total{method="GET",route="/v1/clock",status="200"}' in metrics
        assert 'route="<unmatched>",status="404"' in metrics
        assert "http_request_duration_seconds_bucket" in metrics
        assert "log_records_dropped_total" in metrics
