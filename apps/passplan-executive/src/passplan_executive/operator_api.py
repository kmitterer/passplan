"""passplan-executive's operator routes (design.md §2.3, §4.9).

Every route needs ``X-Demo-User`` and ``X-Demo-Role`` (``operator`` or ``ops-lead``); only
the Ops Lead may grant or deny and pause or resume, anything else is 403 (REQ-054). It
answers 200 with the resulting state, 404 for an unknown ID, and 409 problem+json when a
rule refuses it: ``type`` ``urn:passplan:problem:<code>``, ``detail`` ``"<code>: <text>"``.
A repeated ``Idempotency-Key`` replays the first 200 or 409 answer.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated, Any, Literal

from contracts.fields import CONTACT_ID_PATTERN, ID_PATTERN, Id
from contracts.lists import REASON_MAX_LENGTH
from fastapi import APIRouter, Depends, Header, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from service_kit.bodies import RequestBody
from service_kit.idempotency import KEY_MAX_LENGTH, IdempotencyCache, fingerprint
from service_kit.problem import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE_PREFIX, Problem, ProblemError

from passplan_executive import operator_requests as ops
from passplan_executive.api import (
    NOT_READY,
    ContactDetail,
    SpacecraftView,
    _detail,
    _executive,
    _now,
    spacecraft_view,
)
from passplan_executive.domain import ContactExecution, Spacecraft
from passplan_executive.engine import Ctx
from passplan_executive.service import Executive

router = APIRouter(prefix="/v1")

USER_MAX_LENGTH = 64
SELECTION_MAX = 100

Reason = Annotated[str, Field(min_length=1, max_length=REASON_MAX_LENGTH)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        min_length=1,
        max_length=KEY_MAX_LENGTH,
        description="Repeating a request with the same key replays the first answer",
    ),
]
ContactPath = Annotated[str, Path(pattern=CONTACT_ID_PATTERN)]
IdPath = Annotated[str, Path(pattern=ID_PATTERN)]

PROBLEMS: dict[int | str, dict[str, Any]] = {
    403: {"model": Problem, "description": "No demo user, or a role that may not do this"},
    404: {"model": Problem, "description": "Unknown ID"},
    409: {
        "model": Problem,
        "description": "Refused by a rule; detail starts with the reason code (docs/logging.md)",
    },
    422: {"model": Problem, "description": "The request is not valid"},
    **NOT_READY,
}


class OperatorRequest(RequestBody):
    """Any operator request: an optional reason, kept in the operator-action record."""

    reason: Reason | None = None


class PromptResponse(OperatorRequest):
    response: Literal["retry", "cancel"]


class Selection(OperatorRequest):
    """One or more spacecraft; each gets its own record, sharing one ``selection_id``."""

    scids: Annotated[list[Id], Field(min_length=1, max_length=SELECTION_MAX)]


class ModeSelection(Selection):
    mode: Literal["automated", "manual"]


class SelectionResult(BaseModel):
    selection_id: str
    spacecraft: list[SpacecraftView]


# ---------------------------------------------------------------- roles


def _actor(
    x_demo_user: Annotated[str | None, Header()] = None,
    x_demo_role: Annotated[str | None, Header()] = None,
) -> ops.Actor:
    """The acting demo user; 403 unless a user with an allowed role (REQ-054)."""
    if x_demo_role not in ops.ROLES or not x_demo_user or len(x_demo_user) > USER_MAX_LENGTH:
        raise ProblemError(
            403, "forbidden", "An X-Demo-User with X-Demo-Role operator or ops-lead is required"
        )
    return ops.Actor(user=x_demo_user, role=x_demo_role)


def _ops_lead(actor: Annotated[ops.Actor, Depends(_actor)]) -> ops.Actor:
    if actor.role != ops.OPS_LEAD:
        raise ProblemError(403, "forbidden", "Only the Ops Lead may do this (REQ-054)")
    return actor


AnyRole = Annotated[ops.Actor, Depends(_actor)]
OpsLead = Annotated[ops.Actor, Depends(_ops_lead)]


# ---------------------------------------------------------------- running a request


def _cache(request: Request) -> IdempotencyCache:
    cache: IdempotencyCache | None = getattr(request.app.state, "operator_idempotency", None)
    if cache is None:
        cache = request.app.state.operator_idempotency = IdempotencyCache(size=10_000)
    return cache


def _answer(status: int, body: Any) -> JSONResponse:
    if status >= 400:
        return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE)
    return JSONResponse(body, status_code=status)


async def _run(
    request: Request,
    key: str | None,
    parts: tuple[Any, ...],
    operation: Callable[[Executive], Any],
) -> JSONResponse:
    """Run a request once per ``Idempotency-Key``; 404 is not kept."""
    executive = _executive(request)
    request_print = fingerprint(request.method, request.url.path, *parts)
    if key is not None:
        replay = _cache(request).get(key, request_print)
        if replay is not None:
            return _answer(*replay)
    try:
        body = await operation(executive)
        status = 200
    except ops.NotFound as exc:
        raise ProblemError(404, f"{exc.kind}-not-found", str(exc)) from exc
    except ops.Refused as exc:
        status = 409
        body = {
            "type": f"{PROBLEM_TYPE_PREFIX}{exc.code}",
            "title": "Refused by a rule",
            "status": 409,
            "detail": exc.detail,
            "code": exc.code,
        }
    if key is not None:
        _cache(request).put(key, request_print, status, body)
    return _answer(status, body)


async def _on_contact(
    executive: Executive,
    *,
    request: Request,
    actor: ops.Actor,
    action: str,
    scid: str,
    fn: Callable[[Ctx], ContactExecution],
) -> dict[str, Any]:
    try:
        contact = await executive.operate(scid, fn)
    except ops.Refused as exc:
        ops.refused(actor, action, exc, scid)
        raise
    detail = _detail(contact, executive.fleet[scid], executive, _now(request))
    return detail.model_dump(mode="json", exclude_none=True)


def _scid_of_contact(executive: Executive, contact_id: str) -> str:
    sc = ops.find_contact(executive.fleet, contact_id)
    if sc is None:
        raise ops.NotFound("contact", contact_id)
    return sc.scid


def _reason(body: OperatorRequest | None) -> str | None:
    return body.reason if body is not None else None


def _with_reason(actor: ops.Actor, body: OperatorRequest | None) -> ops.Actor:
    return ops.Actor(actor.user, actor.role, _reason(body), actor.selection_id)


# ---------------------------------------------------------------- contacts


@router.post(
    "/contacts/{contact_id}/hold",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Hold an active contact: automation starts nothing more (REQ-043)",
    tags=["operator"],
)
async def hold_contact(
    request: Request,
    *,
    contact_id: ContactPath,
    actor: AnyRole,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)

    async def operation(executive: Executive) -> dict[str, Any]:
        scid = _scid_of_contact(executive, contact_id)
        return await _on_contact(
            executive=executive,
            request=request,
            actor=who,
            action="contact.hold",
            scid=scid,
            fn=lambda ctx: ops.hold(ctx, contact_id, who),
        )

    return await _run(request, idempotency_key, (_dump(body),), operation)


@router.post(
    "/contacts/{contact_id}/resume",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Resume a held contact (REQ-044)",
    tags=["operator"],
)
async def resume_contact(
    request: Request,
    *,
    contact_id: ContactPath,
    actor: AnyRole,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)

    async def operation(executive: Executive) -> dict[str, Any]:
        scid = _scid_of_contact(executive, contact_id)
        return await _on_contact(
            executive=executive,
            request=request,
            actor=who,
            action="contact.resume",
            scid=scid,
            fn=lambda ctx: ops.resume(ctx, contact_id, who),
        )

    return await _run(request, idempotency_key, (_dump(body),), operation)


@router.post(
    "/contacts/{contact_id}/activities/{activity_id}/start",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Start a planned template or listed dynamic activity now, in any mode",
    tags=["operator"],
)
async def start_activity(
    request: Request,
    *,
    contact_id: ContactPath,
    activity_id: IdPath,
    actor: AnyRole,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)

    async def operation(executive: Executive) -> dict[str, Any]:
        scid = _scid_of_contact(executive, contact_id)
        return await _on_contact(
            executive=executive,
            request=request,
            actor=who,
            action="activity.start",
            scid=scid,
            fn=lambda ctx: ops.start_activity(ctx, contact_id, activity_id, who),
        )

    return await _run(request, idempotency_key, (_dump(body),), operation)


@router.post(
    "/contacts/{contact_id}/activities/{activity_id}/cancel",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Cancel the activity's task, or a planned template activity (REQ-039)",
    tags=["operator"],
)
async def cancel_activity(
    request: Request,
    *,
    contact_id: ContactPath,
    activity_id: IdPath,
    actor: AnyRole,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)

    async def operation(executive: Executive) -> dict[str, Any]:
        scid = _scid_of_contact(executive, contact_id)
        return await _on_contact(
            executive=executive,
            request=request,
            actor=who,
            action="activity.cancel",
            scid=scid,
            fn=lambda ctx: ops.cancel_activity(ctx, contact_id, activity_id, who),
        )

    return await _run(request, idempotency_key, (_dump(body),), operation)


# ---------------------------------------------------------------- prompts and approvals


@router.post(
    "/prompts/{prompt_id}/respond",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Answer a prompt: retry (a new execution once this one ends) or cancel (BD-56)",
    tags=["operator"],
)
async def respond_prompt(
    request: Request,
    *,
    prompt_id: IdPath,
    actor: AnyRole,
    body: PromptResponse,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)

    async def operation(executive: Executive) -> dict[str, Any]:
        sc = ops.find_prompt(executive.fleet, prompt_id)
        if sc is None:
            raise ops.NotFound("prompt", prompt_id)
        return await _on_contact(
            executive=executive,
            request=request,
            actor=who,
            action="prompt.respond",
            scid=sc.scid,
            fn=lambda ctx: ops.respond(ctx, prompt_id, body.response, who),
        )

    return await _run(request, idempotency_key, (_dump(body),), operation)


async def _approval(
    request: Request,
    *,
    approval_id: str,
    who: ops.Actor,
    action: str,
    fn: Callable[[Ctx], ContactExecution],
    key: str | None,
    body: OperatorRequest | None,
) -> JSONResponse:
    async def operation(executive: Executive) -> dict[str, Any]:
        sc = ops.find_approval(executive.fleet, approval_id)
        if sc is None:
            raise ops.NotFound("approval", approval_id)
        return await _on_contact(
            executive=executive, request=request, actor=who, action=action, scid=sc.scid, fn=fn
        )

    return await _run(request, key, (_dump(body),), operation)


@router.post(
    "/approvals/{approval_id}/grant",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Grant a hazardous activity's approval (Ops Lead, REQ-023)",
    tags=["operator"],
)
async def grant_approval(
    request: Request,
    *,
    approval_id: IdPath,
    actor: OpsLead,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)
    return await _approval(
        request=request,
        approval_id=approval_id,
        who=who,
        action="approval.grant",
        fn=lambda ctx: ops.grant(ctx, approval_id, who),
        key=idempotency_key,
        body=body,
    )


@router.post(
    "/approvals/{approval_id}/deny",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Deny it: the activity is cancelled, approval-denied (Ops Lead, REQ-023)",
    tags=["operator"],
)
async def deny_approval(
    request: Request,
    *,
    approval_id: IdPath,
    actor: OpsLead,
    body: OperatorRequest,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    who = _with_reason(actor, body)
    return await _approval(
        request=request,
        approval_id=approval_id,
        who=who,
        action="approval.deny",
        fn=lambda ctx: ops.deny(ctx, approval_id, who),
        key=idempotency_key,
        body=body,
    )


# ---------------------------------------------------------------- selections


async def _selection(
    request: Request,
    *,
    actor: ops.Actor,
    body: Selection,
    key: str | None,
    fn: Callable[[Ctx, ops.Actor], Spacecraft],
) -> JSONResponse:
    async def operation(executive: Executive) -> dict[str, Any]:
        who = ops.Actor(actor.user, actor.role, body.reason, str(uuid.uuid4()))
        views = []
        for scid in dict.fromkeys(body.scids):
            sc = await executive.operate(scid, lambda ctx: fn(ctx, who))
            views.append(spacecraft_view(sc, _now(request)))
        result = SelectionResult(selection_id=who.selection_id or "", spacecraft=views)
        return result.model_dump(mode="json", exclude_none=True)

    return await _run(request, key, (_dump(body),), operation)


@router.post(
    "/selections/pause",
    response_model=SelectionResult,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Pause the selected spacecraft: no task starts (Ops Lead, REQ-040)",
    tags=["operator"],
)
async def pause_selection(
    request: Request,
    *,
    actor: OpsLead,
    body: Selection,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    return await _selection(
        request=request, actor=actor, body=body, key=idempotency_key, fn=ops.pause
    )


@router.post(
    "/selections/resume",
    response_model=SelectionResult,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Resume the selected spacecraft (Ops Lead, REQ-041)",
    tags=["operator"],
)
async def resume_selection(
    request: Request,
    *,
    actor: OpsLead,
    body: Selection,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    return await _selection(
        request=request, actor=actor, body=body, key=idempotency_key, fn=ops.unpause
    )


@router.put(
    "/selections/dynamic-list-mode",
    response_model=SelectionResult,
    response_model_exclude_none=True,
    responses=PROBLEMS,
    summary="Set the DynamicListMode of the selected spacecraft (REQ-038)",
    tags=["operator"],
)
async def set_dynamic_list_mode(
    request: Request,
    *,
    actor: AnyRole,
    body: ModeSelection,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    mode = body.mode
    return await _selection(
        request=request,
        actor=actor,
        body=body,
        key=idempotency_key,
        fn=lambda ctx, who: ops.set_mode(ctx, mode, who),
    )


def _dump(body: BaseModel | None) -> dict[str, Any]:
    return body.model_dump(mode="json") if body is not None else {}
