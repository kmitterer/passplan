"""passplan-administrator HTTP API (design.md §2.3, §5.3)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from contracts import Arguments, DynamicListUpdate, ProcedureUpdate, TemplateUpdate
from contracts.catalog import CONTACT_TYPE_PATTERN
from contracts.fields import ID_PATTERN, Id
from contracts.lists import REASON_MAX_LENGTH
from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from service_kit.bodies import RequestBody
from service_kit.idempotency import KEY_MAX_LENGTH, IdempotencyCache, fingerprint
from service_kit.postgres import Database
from service_kit.problem import Problem, ProblemError
from simclock import SimClock
from sqlalchemy.exc import DBAPIError

from passplan_administrator.catalog import Catalog
from passplan_administrator.content import LoadedProcedure
from passplan_administrator.dynamic_lists import DynamicLists
from passplan_administrator.lists import NotListedError

ROLES = frozenset({"operator", "ops-lead"})
USER_MAX_LENGTH = 64

router = APIRouter(prefix="/v1")

ScidPath = Annotated[str, Path(pattern=ID_PATTERN, description="Spacecraft ID")]
ActivityPath = Annotated[str, Path(pattern=ID_PATTERN)]
Reason = Annotated[str, Field(min_length=1, max_length=REASON_MAX_LENGTH)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        min_length=1,
        max_length=KEY_MAX_LENGTH,
        description="Repeating a request with the same key replays the first response",
    ),
]

PROBLEMS: dict[int | str, dict[str, Any]] = {
    403: {"model": Problem, "description": "No demo user, or a role other than operator/ops-lead"},
    422: {"model": Problem, "description": "The request is not valid"},
    503: {"model": Problem, "description": "Clock, database or catalog not ready"},
}


class AddActivity(RequestBody):
    """Add a dynamic activity. ``position`` is 0-based; default and past the end: last."""

    procedure_id: Id
    arguments: Arguments = Field(default_factory=dict)
    position: Annotated[int, Field(ge=0)] | None = None
    reason: Reason | None = None


class MoveActivity(RequestBody):
    """Move a listed activity to ``position`` (0-based; past the end: last)."""

    position: Annotated[int, Field(ge=0)]
    reason: Reason | None = None


class ActivityAdded(BaseModel):
    """The new activity's ID and the list after the change."""

    activity_id: str
    list: DynamicListUpdate


# ---------------------------------------------------------------------- dependencies


def _catalog(request: Request) -> Catalog:
    catalog: Catalog = request.app.state.catalog
    if not catalog.synced.is_set():
        raise ProblemError(503, "catalog-not-ready", "The content has not been read yet")
    return catalog


def _lists(request: Request) -> DynamicLists:
    database: Database = request.app.state.database
    clock: SimClock = request.app.state.runtime.clock
    if not database.migrated.is_set():
        raise ProblemError(503, "database-not-ready", "The database is not ready")
    if not clock.known:
        raise ProblemError(503, "clock-unknown", "No clock anchor received yet")
    lists: DynamicLists = request.app.state.lists
    return lists


def _demo_user(
    x_demo_user: Annotated[str | None, Header()] = None,
    x_demo_role: Annotated[str | None, Header()] = None,
) -> str:
    """The acting user; 403 unless a demo user with an allowed role (REQ-054)."""
    user, role = x_demo_user, x_demo_role
    if role not in ROLES or not user or len(user) > USER_MAX_LENGTH:
        raise ProblemError(
            403, "forbidden", "An X-Demo-User with X-Demo-Role operator or ops-lead is required"
        )
    return user


async def _guarded[T](operation: Callable[[], Awaitable[T]]) -> T:
    try:
        return await operation()
    except NotListedError as exc:
        raise ProblemError(404, "activity-not-listed", "The activity is not on the list") from exc
    except DBAPIError as exc:
        raise ProblemError(503, "database-unavailable", "The database is not reachable") from exc


async def _idempotent(
    request: Request,
    key: str | None,
    parts: tuple[Any, ...],
    operation: Callable[[], Awaitable[tuple[int, Any]]],
) -> Response:
    cache: IdempotencyCache = request.app.state.idempotency
    request_fingerprint = fingerprint(request.method, request.url.path, *parts)
    if key is not None:
        replay = cache.get(key, request_fingerprint)
        if replay is not None:
            return _response(*replay)
    status, body = await operation()
    if key is not None:
        cache.put(key, request_fingerprint, status, body)
    return _response(status, body)


def _response(status: int, body: Any) -> Response:
    if body is None:
        return Response(status_code=status)
    return JSONResponse(body, status_code=status)


DemoUser = Annotated[str, Depends(_demo_user)]


# ---------------------------------------------------------------------- catalog


@router.get(
    "/procedures",
    response_model=list[ProcedureUpdate],
    responses={503: PROBLEMS[503]},
    summary="The published procedures",
    tags=["procedures"],
)
async def list_procedures(request: Request) -> list[ProcedureUpdate]:
    catalog = _catalog(request)
    return [catalog.procedures[key].payload for key in sorted(catalog.procedures)]


@router.get(
    "/procedures/{procedure_id}",
    response_model=ProcedureUpdate,
    responses={404: {"model": Problem}, 503: PROBLEMS[503]},
    summary="One procedure",
    tags=["procedures"],
)
async def get_procedure(
    request: Request, procedure_id: Annotated[str, Path(pattern=ID_PATTERN)]
) -> ProcedureUpdate:
    return _procedure(request, procedure_id).payload


@router.get(
    "/procedures/{procedure_id}/script",
    response_class=Response,
    responses={
        200: {"content": {"text/x-python": {}}, "description": "The script"},
        404: {"model": Problem},
        503: PROBLEMS[503],
    },
    summary="A procedure's script: async def run(ctx, args)",
    tags=["procedures"],
)
async def get_script(
    request: Request, procedure_id: Annotated[str, Path(pattern=ID_PATTERN)]
) -> Response:
    procedure = _procedure(request, procedure_id)
    return Response(
        procedure.script,
        media_type="text/x-python; charset=utf-8",
        headers={"X-Procedure-Revision": procedure.payload.revision},
    )


def _procedure(request: Request, procedure_id: str) -> LoadedProcedure:
    procedure = _catalog(request).procedures.get(procedure_id)
    if procedure is None:
        raise ProblemError(404, "procedure-not-found", "No such procedure")
    return procedure


@router.get(
    "/templates",
    response_model=list[TemplateUpdate],
    responses={503: PROBLEMS[503]},
    summary="The published contact templates",
    tags=["templates"],
)
async def list_templates(request: Request) -> list[TemplateUpdate]:
    catalog = _catalog(request)
    return [catalog.templates[key].payload for key in sorted(catalog.templates)]


@router.get(
    "/templates/{contact_type}",
    response_model=TemplateUpdate,
    responses={404: {"model": Problem}, 503: PROBLEMS[503]},
    summary="One contact template",
    tags=["templates"],
)
async def get_template(
    request: Request, contact_type: Annotated[str, Path(pattern=CONTACT_TYPE_PATTERN)]
) -> TemplateUpdate:
    template = _catalog(request).templates.get(contact_type)
    if template is None:
        raise ProblemError(404, "template-not-found", "No such template")
    return template.payload


# ---------------------------------------------------------------------- dynamic lists


@router.get(
    "/spacecraft/{scid}/dynamic-list",
    response_model=DynamicListUpdate,
    response_model_exclude_none=True,
    responses={503: PROBLEMS[503]},
    summary="The spacecraft's dynamic list, as its latest dynamic-list.update",
    tags=["dynamic lists"],
)
async def get_dynamic_list(request: Request, scid: ScidPath) -> DynamicListUpdate:
    lists = _lists(request)
    return await _guarded(lambda: lists.current(scid))


@router.post(
    "/spacecraft/{scid}/dynamic-list/activities",
    status_code=201,
    response_model=ActivityAdded,
    responses={**PROBLEMS},
    summary="Add an activity (default at the end)",
    tags=["dynamic lists"],
)
async def add_activity(
    request: Request,
    *,
    scid: ScidPath,
    body: AddActivity,
    user: DemoUser,
    idempotency_key: IdempotencyKey = None,
) -> Response:
    lists = _lists(request)
    catalog = _catalog(request)

    async def add() -> tuple[int, Any]:
        if body.procedure_id not in catalog.procedures:
            raise ProblemError(422, "unknown-procedure", "No such procedure, or it is retired")
        activity_id, after = await _guarded(
            lambda: lists.add_by_operator(
                scid,
                procedure_id=body.procedure_id,
                arguments=body.arguments,
                position=body.position,
                actor=user,
                reason=body.reason,
            )
        )
        return 201, {"activity_id": activity_id, "list": after.to_wire()}

    return await _idempotent(
        request, idempotency_key, (scid, user, body.model_dump(exclude_none=True)), add
    )


@router.delete(
    "/spacecraft/{scid}/dynamic-list/activities/{activity_id}",
    status_code=204,
    response_class=Response,
    responses={404: {"model": Problem, "description": "Not listed"}, **PROBLEMS},
    summary="Remove a listed activity",
    tags=["dynamic lists"],
)
async def remove_activity(
    request: Request,
    *,
    scid: ScidPath,
    activity_id: ActivityPath,
    reason: Annotated[str | None, Query(min_length=1, max_length=REASON_MAX_LENGTH)] = None,
    user: DemoUser,
    idempotency_key: IdempotencyKey = None,
) -> Response:
    lists = _lists(request)

    async def remove() -> tuple[int, Any]:
        await _guarded(lambda: lists.remove(scid, activity_id, user, reason))
        return 204, None

    return await _idempotent(request, idempotency_key, (scid, activity_id, user, reason), remove)


@router.post(
    "/spacecraft/{scid}/dynamic-list/activities/{activity_id}/move",
    response_model=DynamicListUpdate,
    responses={404: {"model": Problem, "description": "Not listed"}, **PROBLEMS},
    summary="Move a listed activity",
    tags=["dynamic lists"],
)
async def move_activity(
    request: Request,
    *,
    scid: ScidPath,
    activity_id: ActivityPath,
    body: MoveActivity,
    user: DemoUser,
    idempotency_key: IdempotencyKey = None,
) -> Response:
    lists = _lists(request)

    async def move() -> tuple[int, Any]:
        after = await _guarded(
            lambda: lists.move(scid, activity_id, body.position, user, body.reason)
        )
        return 200, after.to_wire()

    return await _idempotent(
        request,
        idempotency_key,
        (scid, activity_id, user, body.model_dump(exclude_none=True)),
        move,
    )
