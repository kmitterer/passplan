"""ground: the ground station emulator (design.md §6.5).

Follows the latest contact schedule per spacecraft, publishes ``signal.acquire`` at AOS
and ``signal.lose`` at LOS, and forwards telecommands (``command-control.uplink.v1`` to
``ground.space-uplink.v1``) and telemetry frames (``spacecraft.space-downlink.v1`` to
``ground.downlink.v1``) only while the spacecraft's link is up. Serves the links up now.
"""

from __future__ import annotations

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, component, serve, standard_components
from service_kit.kafka import EventProducer
from service_kit.redis_store import RedisStore

from ground.api import router
from ground.station import Station, consumers

SERVICE = "ground"


def create_app(settings: Settings | None = None) -> FastAPI:
    """The app: Kafka, Redis, the shared clock, the station and its three consumers."""
    settings = settings or Settings.from_env(SERVICE)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    if settings.redis is None:
        raise ValueError("ground needs Redis settings")
    redis = component(runtime, RedisStore).client
    producer = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    station = runtime.add(
        Station(runtime.clock, producer, redis, ready_to_publish=producer.started.wait)
    )
    for consumer in consumers(settings.kafka_bootstrap_servers, SERVICE, station, redis):
        runtime.add(consumer)
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.station = station
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
