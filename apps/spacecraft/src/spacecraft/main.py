"""spacecraft: the spacecraft emulator (design.md §6.4).

One vehicle per spacecraft of the scenario. Receives telecommands on
``ground.space-uplink.v1``, works out their effects on simulated time and sends telemetry
frames with the acknowledgements on ``spacecraft.space-downlink.v1`` while its transmitter
is on. Serves the vehicles' values and the ``set-telemetry`` fault.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, component, serve, standard_components
from service_kit.kafka import EventProducer
from service_kit.redis_store import RedisStore

from spacecraft.api import router
from spacecraft.fleet import Fleet, uplink_consumer

SERVICE = "spacecraft"


def create_app(
    settings: Settings | None = None,
    *,
    content_dir: Path | None = None,
    scenario: str | None = None,
) -> FastAPI:
    """The app: Kafka, Redis, the shared clock, the vehicles and the uplink consumer."""
    settings = settings or Settings.from_env(SERVICE)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    if settings.redis is None:
        raise ValueError("spacecraft needs Redis settings")
    redis = component(runtime, RedisStore).client
    producer = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    fleet = runtime.add(
        Fleet(
            runtime.clock,
            producer,
            redis,
            content_dir=content_dir or Path(os.environ.get("CONTENT_DIR", "content")),
            scenario_name=scenario or os.environ.get("SCENARIO", "default"),
            ready_to_publish=producer.started.wait,
        )
    )
    runtime.add(uplink_consumer(settings.kafka_bootstrap_servers, SERVICE, fleet, redis))
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.fleet = fleet
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
