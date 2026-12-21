"""mission-planning: application entry point."""

from __future__ import annotations

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, serve, standard_components

SERVICE = "mission-planning"


def create_app(settings: Settings | None = None) -> FastAPI:
    """The mission-planning app: Kafka, Redis, the shared clock and the standard endpoints."""
    settings = settings or Settings.from_env(SERVICE)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    return build_app(runtime, title=SERVICE, description=__doc__ or "")


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
