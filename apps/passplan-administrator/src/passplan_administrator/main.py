"""passplan-administrator: application entry point."""

from __future__ import annotations

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, serve, standard_components
from service_kit.postgres import Database

SERVICE = "passplan-administrator"
MIGRATIONS = "passplan_administrator:migrations"


def create_app(settings: Settings | None = None) -> FastAPI:
    """The app: PostgreSQL (migrated on start), Kafka, Redis and the shared clock."""
    settings = settings or Settings.from_env(SERVICE, use_postgres=True)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    if settings.postgres is not None:
        runtime.add(Database(settings.postgres, migrations=MIGRATIONS))
    return build_app(runtime, title=SERVICE, description=__doc__ or "")


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
