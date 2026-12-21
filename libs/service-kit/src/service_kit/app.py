"""Builds an application's FastAPI app with the endpoints every application serves.

``/healthz`` (REQ-901), ``/readyz`` (REQ-902), ``/metrics`` (REQ-904), ``GET /v1/clock``
and ``/openapi.json``, problem+json errors, and the observability middleware.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from service_kit import clock, tracing
from service_kit.kafka import KafkaProbe
from service_kit.middleware import ObservabilityMiddleware
from service_kit.problem import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE_PREFIX, install_problem_handlers
from service_kit.redis_store import RedisStore
from service_kit.runtime import ServiceRuntime


class Health(BaseModel):
    status: str


class Readiness(BaseModel):
    status: str
    checks: dict[str, bool]


probes = APIRouter(tags=["probes"])


@probes.get("/healthz", response_model=Health, summary="Liveness: the process is running")
async def healthz() -> Health:
    return Health(status="ok")


@probes.get(
    "/readyz",
    response_model=Readiness,
    responses={503: {"description": "Not ready: a dependency, the clock or shutdown"}},
    summary="Readiness: dependencies reachable and the clock anchor known",
)
async def readyz(request: Request) -> Response:
    runtime: ServiceRuntime = request.app.state.runtime
    checks = dict(runtime.checks)
    if runtime.shutting_down:
        checks["shutdown"] = False
    if runtime.ready():
        return JSONResponse({"status": "ready", "checks": checks})
    return JSONResponse(
        {
            "type": f"{PROBLEM_TYPE_PREFIX}not-ready",
            "title": "Not ready",
            "status": 503,
            "checks": checks,
        },
        status_code=503,
        media_type=PROBLEM_MEDIA_TYPE,
    )


@probes.get("/metrics", summary="Prometheus metrics", response_class=Response)
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def standard_components(runtime: ServiceRuntime, *, follow_clock: bool = True) -> None:
    """Kafka probe, Redis (when configured) and the clock follower."""
    settings = runtime.settings
    runtime.add(KafkaProbe(settings.kafka_bootstrap_servers, settings.service_name))
    if settings.redis is not None:
        runtime.add(RedisStore(settings.redis, settings.service_name))
    if follow_clock:
        runtime.add(
            clock.clock_follower(
                runtime.clock, settings.kafka_bootstrap_servers, settings.service_name
            )
        )


def build_app(
    runtime: ServiceRuntime,
    *,
    title: str,
    description: str = "",
    routers: Sequence[APIRouter] = (),
) -> FastAPI:
    """The FastAPI app of one application."""
    tracing.setup_tracing(runtime.settings.service_name, runtime.settings.service_version)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await runtime.startup()
        try:
            yield
        finally:
            await runtime.shutdown()

    app = FastAPI(
        title=title,
        description=description,
        version=runtime.settings.service_version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.runtime = runtime
    install_problem_handlers(app)
    app.add_middleware(ObservabilityMiddleware, runtime=runtime)
    app.include_router(probes)
    app.include_router(clock.router)
    for router in routers:
        app.include_router(router)
    return app


def component[T](runtime: ServiceRuntime, kind: type[T]) -> T:
    """The first registered component of ``kind``."""
    for candidate in runtime.components:
        if isinstance(candidate, kind):
            return candidate
    raise LookupError(kind.__name__)
