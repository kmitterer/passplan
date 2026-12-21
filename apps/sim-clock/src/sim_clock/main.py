"""sim-clock: owns simulated time. Publishes the clock anchor and serves ``PUT /v1/clock``.

The scenario runner comes in a later increment.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import OrderedDict
from pathlib import Path
from typing import Annotated

from contracts import MAX_SPEED
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator
from service_kit import ServiceRuntime, Settings, build_app, component, serve
from service_kit.bodies import RequestBody
from service_kit.clock import ClockView, clock_view
from service_kit.kafka import EventProducer, KafkaProbe
from service_kit.problem import Problem, ProblemError
from service_kit.redis_store import RedisStore

from sim_clock.scenario import ScenarioClock, load_scenario
from sim_clock.service import AnchorStore, ClockService, EventPublisher, RedisAnchorStore

SERVICE = "sim-clock"
IDEMPOTENCY_CACHE_SIZE = 1024


class ClockChange(RequestBody):
    """A speed change, a pause or a resume. At least one field; unknown fields are refused."""

    speed: float | None = Field(default=None, gt=0, le=MAX_SPEED, description="0 < speed <= 60")
    paused: bool | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> ClockChange:
        if self.speed is None and self.paused is None:
            raise ValueError("give speed, paused or both")
        return self


class IdempotencyCache:
    """Replays the response to a repeated ``Idempotency-Key`` (in memory, bounded)."""

    def __init__(self, size: int = IDEMPOTENCY_CACHE_SIZE) -> None:
        self._size = size
        self._entries: OrderedDict[str, tuple[str, dict[str, object]]] = OrderedDict()

    def get(self, key: str, fingerprint: str) -> dict[str, object] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry[0] != fingerprint:
            raise ProblemError(
                422, "idempotency-key-reused", "This Idempotency-Key was used with another body"
            )
        return entry[1]

    def put(self, key: str, fingerprint: str, body: dict[str, object]) -> None:
        self._entries[key] = (fingerprint, body)
        self._entries.move_to_end(key)
        while len(self._entries) > self._size:
            self._entries.popitem(last=False)


router = APIRouter(tags=["clock"])


@router.put(
    "/v1/clock",
    response_model=ClockView,
    responses={
        422: {"model": Problem, "description": "Speed out of range or empty request"},
        503: {"model": Problem, "description": "Redis or Kafka unavailable"},
    },
    summary="Change the speed, pause or resume",
)
async def put_clock(
    change: ClockChange,
    request: Request,
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
) -> JSONResponse:
    service: ClockService = request.app.state.clock_service
    cache: IdempotencyCache = request.app.state.idempotency
    fingerprint = hashlib.sha256(
        json.dumps(change.model_dump(exclude_none=True), sort_keys=True).encode()
    ).hexdigest()
    if idempotency_key is not None:
        replay = cache.get(idempotency_key, fingerprint)
        if replay is not None:
            return JSONResponse(replay)
    await service.change(speed=change.speed, paused=change.paused)
    body = clock_view(service.clock).model_dump(mode="json")
    if idempotency_key is not None:
        cache.put(idempotency_key, fingerprint, body)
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
