"""passplan-administrator: procedures, contact templates and dynamic lists.

Publishes the procedures and templates found in the content folder (``passplan.procedure.v1``,
``passplan.template.v1``) and owns every spacecraft's dynamic list
(``passplan.dynamic-list.v1``), which operators edit here and Mission Planning adds to.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, serve, standard_components
from service_kit.idempotency import IdempotencyCache
from service_kit.kafka import EventProducer
from service_kit.outbox import OutboxRelay
from service_kit.postgres import Database

from passplan_administrator.api import router
from passplan_administrator.catalog import Catalog
from passplan_administrator.consumers import ActivityHandler, activity_consumer
from passplan_administrator.dynamic_lists import DynamicLists

SERVICE = "passplan-administrator"
MIGRATIONS = "passplan_administrator:migrations"


def create_app(settings: Settings | None = None, *, content_dir: Path | None = None) -> FastAPI:
    """The app: PostgreSQL (migrated on start), Kafka, Redis, the clock, catalog and lists."""
    settings = settings or Settings.from_env(SERVICE, use_postgres=True)
    if settings.postgres is None:
        raise ValueError("passplan-administrator needs PostgreSQL settings")
    content = content_dir or Path(os.environ.get("CONTENT_DIR", "content"))
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    database = runtime.add(Database(settings.postgres, migrations=MIGRATIONS))
    producer = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    relay = runtime.add(OutboxRelay(database, producer))
    catalog = runtime.add(Catalog(content, database, runtime.clock, relay))
    lists = DynamicLists(database, runtime.clock, relay)
    runtime.add(
        activity_consumer(
            settings.kafka_bootstrap_servers, ActivityHandler(lists, database, runtime.clock)
        )
    )
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.database = database
    app.state.catalog = catalog
    app.state.lists = lists
    app.state.idempotency = IdempotencyCache()
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
