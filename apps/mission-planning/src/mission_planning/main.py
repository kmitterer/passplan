"""mission-planning: the Mission Planning emulator (design.md §6.1).

Reads the scenario, schedules its visibilities into contacts, and runs the daily cycle on
simulated time: contact schedules (``mission-planning.contact-schedule.v1``), load files in
``LOADS_DIR`` and ``spc-load`` activities (``mission-planning.activity.v1``).
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from service_kit import ServiceRuntime, Settings, build_app, component, serve, standard_components
from service_kit.kafka import EventProducer
from service_kit.redis_store import RedisStore

from mission_planning.api import router
from mission_planning.outcomes import outcome_consumer
from mission_planning.planner import Planner
from mission_planning.state import PlanningState

SERVICE = "mission-planning"


def create_app(
    settings: Settings | None = None,
    *,
    content_dir: Path | None = None,
    scenario: str | None = None,
    loads_dir: Path | None = None,
) -> FastAPI:
    """The app: Kafka, Redis, the shared clock, the planner and the outcome consumer."""
    settings = settings or Settings.from_env(SERVICE)
    runtime = ServiceRuntime(settings)
    standard_components(runtime)
    if settings.redis is None:
        raise ValueError("mission-planning needs Redis settings")
    state = PlanningState(component(runtime, RedisStore).client)
    producer = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    planner = runtime.add(
        Planner(
            runtime.clock,
            producer,
            state,
            content_dir=content_dir or Path(os.environ.get("CONTENT_DIR", "content")),
            scenario_name=scenario or os.environ.get("SCENARIO", "default"),
            loads_dir=loads_dir or Path(os.environ.get("LOADS_DIR", "data/loads")),
            ready_to_publish=producer.started.wait,
        )
    )
    runtime.add(outcome_consumer(settings.kafka_bootstrap_servers, SERVICE, state))
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.planner = planner
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
