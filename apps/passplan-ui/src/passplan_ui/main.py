"""passplan-ui: the operator's screens (design.md §7.1). Active contacts with live task
progress, upcoming contacts and their forecast, each spacecraft's dynamic list and modes, and
history. Server-rendered HTML with HTMX; server-sent events tell the page which fragment
changed. Pages render from Redis, which is loaded from passplan-executive's API at start-up
and kept current from the topics. The operator's requests (increment 6) go to
passplan-executive and passplan-administrator with the demo user and role.
"""

from __future__ import annotations

import os
from typing import Any

from contracts import topics
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from service_kit import ServiceRuntime, Settings, build_app, serve, standard_components
from service_kit.app import component
from service_kit.fakes import FakeRedis
from service_kit.kafka import EventConsumer
from service_kit.redis_keys import Ui as Keys
from service_kit.redis_store import RedisStore, next_offsets

from passplan_ui import controls
from passplan_ui.executive import HttpExecutive
from passplan_ui.hub import Hub
from passplan_ui.store import UiStore
from passplan_ui.updater import Updater
from passplan_ui.upstream import HttpUpstream
from passplan_ui.views import STATIC_DIR, router

SERVICE = "passplan-ui"
DEFAULT_EXECUTIVE_URL = "http://127.0.0.1:8101"
DEFAULT_ADMINISTRATOR_URL = "http://127.0.0.1:8102"

EVENT_TOPICS = [
    topics.PASSPLAN_CONTACT.name,
    topics.PASSPLAN_TASK.name,
    topics.COMMAND_CONTROL_TASK.name,
    topics.ALERT.name,
    topics.CONTACT_STATUS.name,
    topics.CONTACT_SCHEDULE.name,
    topics.FORECAST.name,
    topics.OPERATOR_ACTION.name,
]
LIST_TOPICS = [topics.DYNAMIC_LIST.name]


def create_app(settings: Settings | None = None) -> FastAPI:
    """The app: Kafka, Redis, the clock, the store, the updater and the screens."""
    settings = settings or Settings.from_env(SERVICE)
    kafka = settings.kafka_bootstrap_servers
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    # Without Redis settings (unit tests only) the store lives in memory.
    redis: Any = (
        component(runtime, RedisStore).client if settings.redis is not None else FakeRedis()
    )
    store = UiStore(redis)
    hub = runtime.add(Hub())
    executive_url = os.environ.get("EXECUTIVE_URL", DEFAULT_EXECUTIVE_URL)
    administrator_url = os.environ.get("ADMINISTRATOR_URL", DEFAULT_ADMINISTRATOR_URL)
    executive = HttpExecutive(executive_url)

    async def saved_offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return await next_offsets(redis, Keys.offset, topic, partitions)

    updater = Updater(store, executive, hub, runtime.clock)
    events = runtime.add(
        EventConsumer(
            "event-consumer",
            kafka,
            SERVICE,
            EVENT_TOPICS,
            updater.handle,
            auto_offset_reset="latest",
            start_offsets=saved_offsets,
        )
    )
    updater.before_load = events.started
    runtime.add(updater)
    runtime.add(
        EventConsumer(
            "list-consumer",
            kafka,
            SERVICE,
            LIST_TOPICS,
            updater.handle,
            auto_offset_reset="earliest",
            start_offsets=saved_offsets,
        )
    )
    app = build_app(
        runtime, title=SERVICE, description=__doc__ or "", routers=[router, controls.router]
    )
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.state.store = store
    app.state.hub = hub
    app.state.executive = executive
    app.state.updater = updater
    app.state.executive_api = HttpUpstream("passplan-executive", executive_url)
    app.state.administrator_api = HttpUpstream("passplan-administrator", administrator_url)
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
