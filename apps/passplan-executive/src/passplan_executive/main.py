"""passplan-executive: builds each spacecraft's contacts from Mission Planning's schedule and
runs them: template and dynamic activities as tasks on command-control, one at a time, within
their bounds, then grades each contact (design.md §4).
"""

from __future__ import annotations

import os

from contracts import topics
from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, serve, standard_components
from service_kit.app import component
from service_kit.kafka import EventConsumer, EventProducer
from service_kit.outbox import OutboxRelay
from service_kit.postgres import Database
from service_kit.redis_keys import Executive as Keys
from service_kit.redis_store import RedisStore, next_offsets

from passplan_executive.api import faults_router, router
from passplan_executive.forecaster import Forecaster
from passplan_executive.operator_api import router as operator_router
from passplan_executive.reconcile import http_lookup
from passplan_executive.service import Executive

SERVICE = "passplan-executive"
MIGRATIONS = "passplan_executive:migrations"
DEFAULT_COMMAND_CONTROL_URL = "http://127.0.0.1:8105"
RELAY_POLL_S = 1.0
"""The relay publishes as soon as a change commits (the service wakes it in process); this
is only the fallback for a wake that never came. Polling PostgreSQL every 20 ms (design.md
§4.6) cost CPU in PostgreSQL and here while idle (TC-49) and bought no latency."""

MAIN_TOPICS = [
    topics.CONTACT_SCHEDULE.name,
    topics.DYNAMIC_LIST.name,
    topics.COMMAND_CONTROL_TASK.name,
]
CATALOG_TOPICS = [topics.PROCEDURE.name, topics.TEMPLATE.name]


def _enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def create_app(settings: Settings | None = None) -> FastAPI:
    """The app: PostgreSQL (migrated on start), Kafka, Redis, the clock and the executive."""
    settings = settings or Settings.from_env(SERVICE, use_postgres=True)
    if settings.postgres is None:
        raise ValueError("passplan-executive needs PostgreSQL settings")
    kafka = settings.kafka_bootstrap_servers
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    redis = component(runtime, RedisStore).client if settings.redis is not None else None
    database = runtime.add(Database(settings.postgres, migrations=MIGRATIONS))
    producer = runtime.add(EventProducer(kafka, SERVICE))
    relay = runtime.add(OutboxRelay(database, producer, poll_interval_s=RELAY_POLL_S))
    command_control = os.environ.get("COMMAND_CONTROL_URL", DEFAULT_COMMAND_CONTROL_URL)
    executive = runtime.add(
        Executive(database, relay, runtime.clock, redis=redis, lookup=http_lookup(command_control))
    )
    forecaster = runtime.add(
        Forecaster(
            lambda: executive.fleet,
            lambda: executive.catalog,
            executive.ready,
            producer,
            runtime.clock,
            redis=redis,
        )
    )
    executive.forecast_hook = forecaster.mark

    async def from_the_beginning(topic: str, partitions: list[int]) -> dict[int, int]:
        return {}

    catalog = runtime.add(
        EventConsumer(
            "catalog-consumer",
            kafka,
            SERVICE,
            CATALOG_TOPICS,
            executive.on_catalog,
            auto_offset_reset="earliest",
            start_offsets=from_the_beginning,
            replay=True,
        )
    )
    executive.catalog_read = catalog.caught_up

    async def saved_offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        if redis is None:
            return {}
        return await next_offsets(redis, Keys.offset, topic, partitions)

    runtime.add(
        EventConsumer(
            "state-consumer",
            kafka,
            SERVICE,
            [topics.SPACECRAFT_STATE.name],
            executive.on_state,
            auto_offset_reset="latest",
            start_offsets=saved_offsets,
        )
    )
    runtime.add(
        EventConsumer(
            "event-consumer",
            kafka,
            SERVICE,
            MAIN_TOPICS,
            executive.on_main,
            group_id=SERVICE,
            auto_offset_reset="earliest",
        )
    )
    routers = [router, operator_router]
    if _enabled("FAULTS_ENABLED"):
        routers.append(faults_router)
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=routers)
    app.state.executive = executive
    app.state.forecaster = forecaster
    app.state.relay = relay
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
