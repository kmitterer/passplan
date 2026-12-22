"""sim-clock: owns simulated time. Publishes the clock anchor and serves ``PUT /v1/clock``.

Its scenario runner posts the scenario's scripted faults to the emulators when simulated time
reaches them; more can be added at run time with ``POST /v1/scenario/faults`` (design.md §6.8).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from contracts import MAX_SPEED, ClockSet
from contracts.fields import Timestamp
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from service_kit import ServiceRuntime, Settings, build_app, component, serve
from service_kit.bodies import RequestBody
from service_kit.clock import contract_from_anchor
from service_kit.idempotency import KEY_MAX_LENGTH, IdempotencyCache, fingerprint
from service_kit.kafka import EventProducer, KafkaProbe
from service_kit.problem import Problem
from service_kit.redis_store import RedisStore

from sim_clock.faults import (
    FaultEntry,
    FaultPoster,
    FaultRunner,
    FaultStore,
    HttpFaultPoster,
    RedisFaultStore,
    Source,
    State,
)
from sim_clock.scenario import FaultTarget, ScenarioClock, ScenarioFault, load_scenario
from sim_clock.service import (
    AnchorStore,
    ClockService,
    EventPublisher,
    RedisAnchorStore,
    topic_recovery,
)

SERVICE = "sim-clock"
TARGET_URLS = {
    "command-control": ("COMMAND_CONTROL_URL", "http://127.0.0.1:8105"),
    "ground": ("GROUND_URL", "http://127.0.0.1:8106"),
    "spacecraft": ("SPACECRAFT_URL", "http://127.0.0.1:8107"),
}
"""Where the scenario runner posts each target's faults: env variable and default."""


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


class FaultView(BaseModel):
    """An entry of the scenario runner's list and what became of it."""

    index: int = Field(description="0-based: the scenario's entries first, then added ones")
    source: Source
    at: Timestamp
    target: FaultTarget
    fault: dict[str, Any]
    state: State = Field(
        description="pending; posted (the target answered 2xx); rejected (the target "
        "refused it with a 4xx; not retried)"
    )
    posted_at: Timestamp | None = Field(default=None, description="Simulated; once posted")


class FaultList(BaseModel):
    """Every entry, in index order."""

    faults: list[FaultView]


def _view(entry: FaultEntry, state: State, posted_at: Any) -> FaultView:
    return FaultView(
        index=entry.index,
        source=entry.source,
        at=entry.fault.at,
        target=entry.fault.target,
        fault=entry.fault.fault,
        state=state,
        posted_at=posted_at,
    )


scenario_router = APIRouter(tags=["scenario"])


@scenario_router.post(
    "/v1/scenario/faults",
    status_code=201,
    response_model=FaultView,
    response_model_exclude_none=True,
    responses={
        422: {"model": Problem, "description": "Bad entry (no `kind`, unknown target, ...)"},
        503: {"model": Problem, "description": "Not ready, or Redis unavailable"},
    },
    summary="Add a scripted fault to the scenario runner",
    description=(
        "Appends the entry to the runner's list, kept in Redis so a restart keeps it. It is "
        "posted to the target's `POST /v1/faults` once simulated time reaches `at` (at once "
        "if it has). The fault body is checked by the target: a 4xx there makes the entry "
        "`rejected`."
    ),
)
async def post_scenario_fault(
    entry: ScenarioFault,
    request: Request,
    idempotency_key: Annotated[str | None, Header(max_length=KEY_MAX_LENGTH)] = None,
) -> JSONResponse:
    runner: FaultRunner = request.app.state.fault_runner
    cache: IdempotencyCache = request.app.state.idempotency
    request_fingerprint = fingerprint("scenario-fault", entry.model_dump(mode="json"))
    if idempotency_key is not None:
        replay = cache.get(idempotency_key, request_fingerprint)
        if replay is not None:
            return JSONResponse(replay[1], status_code=replay[0])
    added = await runner.add(entry)
    body = _view(added, "pending", None).model_dump(mode="json", exclude_none=True)
    if idempotency_key is not None:
        cache.put(idempotency_key, request_fingerprint, 201, body)
    return JSONResponse(body, status_code=201)


@scenario_router.get(
    "/v1/scenario/faults",
    response_model=FaultList,
    response_model_exclude_none=True,
    responses={503: {"model": Problem, "description": "Not ready"}},
    summary="The scenario runner's scripted faults and their state",
)
async def get_scenario_faults(request: Request) -> FaultList:
    runner: FaultRunner = request.app.state.fault_runner
    return FaultList(faults=[_view(*item) for item in runner.entries()])


def create_app(
    settings: Settings | None = None,
    *,
    store: AnchorStore | None = None,
    publisher: EventPublisher | None = None,
    content_dir: Path | None = None,
    scenario: str | None = None,
    fault_store: FaultStore | None = None,
    poster: FaultPoster | None = None,
) -> FastAPI:
    """The sim-clock app. Tests may inject the stores, the publisher and the fault poster."""
    settings = settings or Settings.from_env(SERVICE)
    content = content_dir or Path(os.environ.get("CONTENT_DIR", "content"))
    scenario_name = scenario or os.environ.get("SCENARIO", "default")
    runtime = ServiceRuntime(settings)
    runtime.add(KafkaProbe(settings.kafka_bootstrap_servers, settings.service_name))
    if settings.redis is not None:
        runtime.add(RedisStore(settings.redis, settings.service_name))
    recover = None
    if publisher is None:
        publisher = runtime.add(EventProducer(settings.kafka_bootstrap_servers, SERVICE))
        recover = topic_recovery(settings.kafka_bootstrap_servers)
    if store is None:
        store = RedisAnchorStore(component(runtime, RedisStore).client)
    if fault_store is None:
        fault_store = RedisFaultStore(component(runtime, RedisStore).client)
    if poster is None:
        poster = HttpFaultPoster(
            {target: os.environ.get(env, default) for target, (env, default) in TARGET_URLS.items()}
        )

    def initial() -> ScenarioClock:
        return load_scenario(content, scenario_name).clock

    def scripted() -> tuple[ScenarioFault, ...]:
        return load_scenario(content, scenario_name).faults

    service = runtime.add(ClockService(runtime.clock, store, publisher, initial, recover))
    runner = runtime.add(FaultRunner(runtime.clock, scripted, fault_store, poster))
    app = build_app(
        runtime, title=SERVICE, description=__doc__ or "", routers=[router, scenario_router]
    )
    app.state.clock_service = service
    app.state.fault_runner = runner
    app.state.idempotency = IdempotencyCache()
    return app


def run() -> None:
    """Serve on HTTP_PORT until SIGTERM."""
    serve(create_app())
