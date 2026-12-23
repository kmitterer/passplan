"""sim-clock: owns simulated time. Publishes the clock anchor and serves ``PUT /v1/clock``.

The scenario runner comes in a later increment.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from contracts import MAX_SPEED, ClockSet
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator
from service_kit import ServiceRuntime, Settings, build_app, component, serve
from service_kit.bodies import RequestBody
from service_kit.clock import contract_from_anchor
from service_kit.idempotency import KEY_MAX_LENGTH, IdempotencyCache, fingerprint
from service_kit.kafka import EventProducer, KafkaProbe
from service_kit.problem import Problem
from service_kit.redis_store import RedisStore

from sim_clock.scenario import ScenarioClock, load_scenario
from sim_clock.service import AnchorStore, ClockService, EventPublisher, RedisAnchorStore

SERVICE = "sim-clock"


class ClockChange(RequestBody):
    """A speed change, a pause or a resume. At least one field; unknown fields are refused."""

    speed: float | None = Field(default=None, gt=0, le=MAX_SPEED, description="0 < speed <= 30")
    paused: bool | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> ClockChange:
        if self.speed is None and self.paused is None:
            raise ValueError("give speed, paused or both")
        return self


router = APIRouter(tags=["clock"])


@router.put(
    "/v1/clock",
    response_model=ClockSet,
    responses={
        422: {"model": Problem, "description": "Speed out of range or empty request"},
        503: {"model": Problem, "description": "Redis or Kafka unavailable"},
    },
    summary="Change the speed, pause or resume",
    description=(
        "Returns the new anchor. It takes effect at its `wall_anchor`, 250 ms (real) after "
        "the change, in every application at once; until then `GET /v1/clock` shows the "
        "old one (design.md §3)."
    ),
)
async def put_clock(
    change: ClockChange,
    request: Request,
    idempotency_key: Annotated[str | None, Header(max_length=KEY_MAX_LENGTH)] = None,
) -> JSONResponse:
    service: ClockService = request.app.state.clock_service
    cache: IdempotencyCache = request.app.state.idempotency
    request_fingerprint = fingerprint(change.model_dump(exclude_none=True))
    if idempotency_key is not None:
        replay = cache.get(idempotency_key, request_fingerprint)
        if replay is not None:
            return JSONResponse(replay[1], status_code=replay[0])
    anchor = await service.change(speed=change.speed, paused=change.paused)
    body = contract_from_anchor(anchor).model_dump(mode="json")
    if idempotency_key is not None:
        cache.put(idempotency_key, request_fingerprint, 200, body)
    return JSONResponse(body)


def create_app(
    settings: Settings | None = None,
    *,
    store: AnchorStore | None = None,
    publisher: EventPublisher | None = None,
    content_dir: Path | None = None,
    scenario: str | None = None,
) -> FastAPI:
    """The sim-clock app. Tests may inject the anchor store and the publisher."""
    settings = settings or Settings.from_env(SERVICE)
    content = content_dir or Path(os.environ.get("CONTENT_DIR", "content"))
    scenario_name = scenario or os.environ.get("SCENARIO", "default")
    runtime = ServiceRuntime(settings)
    runtime.add(KafkaProbe(settings.kafka_bootstrap_servers, settings.service_name))
    if settings.redis is not None:
        runtime.add(RedisStore(settings.redis, settings.service_name))
    if publisher is None:
        publisher = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
    if store is None:
        store = RedisAnchorStore(component(runtime, RedisStore).client)

    def initial() -> ScenarioClock:
        return load_scenario(content, scenario_name).clock

    service = runtime.add(ClockService(runtime.clock, store, publisher, initial))
    app = build_app(runtime, title=SERVICE, description=__doc__ or "", routers=[router])
    app.state.clock_service = service
    app.state.idempotency = IdempotencyCache()
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
