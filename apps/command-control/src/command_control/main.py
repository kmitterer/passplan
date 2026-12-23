"""command-control: the Command and Control emulator (design.md §6.3).

Runs procedure scripts for passplan-executive's tasks: fetches each script from
passplan-administrator, runs it against the procedure API, sends its commands on the uplink
and verifies them from the telemetry, and reports begin, advance, prompt and finish. Decodes
every telemetry frame into a spacecraft-state report.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, component, serve, standard_components
from service_kit.kafka import EventProducer
from service_kit.redis_store import RedisStore

from command_control.api import router
from command_control.procedures import AdministratorClient, Fetcher
from command_control.runner import SERVICE, Runner
from command_control.telemetry import TelemetryDecoder, downlink_consumer, task_consumer

__all__ = ["SERVICE", "create_app", "run"]

DEFAULT_ADMINISTRATOR_URL = "http://127.0.0.1:8102"
DEFAULT_LOADS_DIR = "data/loads"


def create_app(
    settings: Settings | None = None,
    *,
    fetcher: Fetcher | None = None,
    loads_dir: Path | None = None,
) -> FastAPI:
    """The app: Kafka, Redis, the shared clock, the runner and its two consumers."""
    settings = settings or Settings.from_env(SERVICE)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    if settings.redis is None:
        raise ValueError("command-control needs Redis settings")
    redis = component(runtime, RedisStore).client
    producer = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    runner = runtime.add(
        Runner(
            runtime.clock,
            producer,
            redis,
            fetcher
            or AdministratorClient(os.environ.get("ADMINISTRATOR_URL", DEFAULT_ADMINISTRATOR_URL)),
            loads_dir=loads_dir or Path(os.environ.get("LOADS_DIR", DEFAULT_LOADS_DIR)),
            ready_to_publish=producer.started.wait,
        )
    )
    decoder = TelemetryDecoder(runner, producer, redis)
    bootstrap = settings.kafka_bootstrap_servers
    runtime.add(task_consumer(bootstrap, SERVICE, runner, redis))
    runtime.add(downlink_consumer(bootstrap, SERVICE, decoder, redis))
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.runner = runner
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
