"""The operator's requests (increment 6, design.md §2.3, §4.9, §5.3, §7).

The page's buttons post forms here (HTMX); each route sends the request to
passplan-executive or passplan-administrator with the demo user and role of the picker
(``X-Demo-User``, ``X-Demo-Role``), which decide whether it is allowed. The answer is
rendered into the page's ``#action-status``: ``#action-done``, or ``#action-error`` with the
refusal's status and ``detail`` (403, 404, 409 ``"<code>: <text>"``, 422), with the same HTTP
status. An accepted request's answer is stored at once and the pages showing it are told
(SSE), so the affected fragment is drawn again without waiting for the event. Every form
may carry ``reason`` (free text, sent when not empty).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from contracts.fields import CONTACT_ID_PATTERN
from contracts.lists import REASON_MAX_LENGTH
from fastapi import APIRouter, Path, Request
from fastapi.responses import Response
from redis.exceptions import RedisError
from service_kit import actions

from passplan_ui.failures import failure
from passplan_ui.updater import Updater
from passplan_ui.upstream import Upstream, UpstreamError, quote
from passplan_ui.views import ID, TEMPLATES, read_form, user_headers

log = logging.getLogger(__name__)

router = APIRouter(prefix="/actions", include_in_schema=False)

Ident = Annotated[str, Path(pattern=ID)]
ContactIdent = Annotated[str, Path(pattern=CONTACT_ID_PATTERN)]
Form = dict[str, list[str]]
Apply = Callable[[Any], Awaitable[None]]

PROMPT_RESPONSES = ("retry", "cancel")
MODES = ("manual", "automated")
SCID = re.compile(ID)


class Invalid(UpstreamError):
    """The form itself isn't valid: nothing is sent."""

    def __init__(self, detail: str) -> None:
        super().__init__(422, detail, "invalid")


# ---------------------------------------------------------------------------- helpers


def _first(form: Form, name: str) -> str:
    return form.get(name, [""])[0].strip()


def _reason(form: Form) -> dict[str, str]:
    reason = _first(form, "reason")[:REASON_MAX_LENGTH]
    return {"reason": reason} if reason else {}


def _position(form: Form, *, required: bool) -> int | None:
    text = _first(form, "position")
    if not text and not required:
        return None
    if not text.isdigit():
        raise Invalid("The position is a whole number from 0 (the top of the list).")
    return int(text)


def _scids(form: Form) -> list[str]:
    scids = list(dict.fromkeys(s.strip() for s in form.get("scid", []) if s.strip()))
    if not scids:
        raise Invalid("Select at least one spacecraft.")
    if not all(SCID.match(s) for s in scids):
        raise Invalid("A selected SCID isn't valid.")
    return scids


def _updater(request: Request) -> Updater:
    updater: Updater = request.app.state.updater
    return updater


def _executive(request: Request) -> Upstream:
    api: Upstream = request.app.state.executive_api
    return api


def _administrator(request: Request) -> Upstream:
    api: Upstream = request.app.state.administrator_api
    return api


def _answer(request: Request, action: str, what: str, error: UpstreamError | None) -> Response:
    status = 200 if error is None else error.status
    context = {"action": action, "what": what, "error": error}
    return TEMPLATES.TemplateResponse(request, "_action.html", context, status_code=status)


async def _send(
    request: Request,
    api: Upstream,
    action: str,
    what: str,
    *,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
    apply: Apply | None = None,
) -> Response:
    """Send one request with the demo user and role, apply its answer, show the outcome."""
    try:
        answer = await api.call(method, path, headers=user_headers(request), body=body, query=query)
    except UpstreamError as exc:
        if exc.status >= 500:
            log.warning(
                "Operator request not sent",
                extra={
                    "event.action": actions.REQUEST_FAILED,
                    **failure(exc),
                    "labels": {"operator_action": action},
                },
            )
        return _answer(request, action, what, exc)
    if apply is not None:
        try:
            await apply(answer)
        except (RedisError, OSError, LookupError, TypeError, ValueError, UpstreamError) as exc:
            # accepted all the same: the page catches up from the events
            log.warning(
                "Operator request's answer not applied",
                extra={
                    "event.action": actions.VIEW_NOT_LOADED,
                    **failure(exc),
                    "labels": {"operator_action": action},
                },
            )
    return _answer(request, action, what, None)


async def _on_contact(
    request: Request, action: str, what: str, path: str, body: dict[str, Any]
) -> Response:
    """A request whose answer is the contact (``GET /v1/contacts/{id}``'s shape)."""

    async def apply(answer: Any) -> None:
        await _updater(request).apply_contact(answer)

    return await _send(
        request, _executive(request), action, what, method="POST", path=path, body=body, apply=apply
    )


async def _on_selection(
    request: Request, action: str, what: str, *, method: str, path: str, body: dict[str, Any]
) -> Response:
    """A request on a selection of spacecraft; its answer lists their statuses."""

    async def apply(answer: Any) -> None:
        await _updater(request).apply_statuses(answer["spacecraft"])

    return await _send(
        request, _executive(request), action, what, method=method, path=path, body=body, apply=apply
    )


# ---------------------------------------------------------------------------- contacts


@router.post("/contacts/{contact_id}/hold")
async def hold(request: Request, contact_id: ContactIdent) -> Response:
    form = await read_form(request)
    path = f"/v1/contacts/{quote(contact_id)}/hold"
    return await _on_contact(request, "contact.hold", f"Hold {contact_id}", path, _reason(form))


@router.post("/contacts/{contact_id}/resume")
async def resume(request: Request, contact_id: ContactIdent) -> Response:
    form = await read_form(request)
    path = f"/v1/contacts/{quote(contact_id)}/resume"
    what = f"Resume {contact_id}"
    return await _on_contact(request, "contact.resume", what, path, _reason(form))


@router.post("/contacts/{contact_id}/activities/{activity_id}/start")
async def start_activity(
    request: Request, contact_id: ContactIdent, activity_id: Ident
) -> Response:
    form = await read_form(request)
    path = f"/v1/contacts/{quote(contact_id)}/activities/{quote(activity_id)}/start"
    what = f"Start {activity_id} in {contact_id}"
    return await _on_contact(request, "activity.start", what, path, _reason(form))


@router.post("/contacts/{contact_id}/activities/{activity_id}/cancel")
async def cancel_activity(
    request: Request, contact_id: ContactIdent, activity_id: Ident
) -> Response:
    form = await read_form(request)
    path = f"/v1/contacts/{quote(contact_id)}/activities/{quote(activity_id)}/cancel"
    what = f"Cancel {activity_id} in {contact_id}"
    return await _on_contact(request, "activity.cancel", what, path, _reason(form))


@router.post("/prompts/{prompt_id}/respond")
async def respond(request: Request, prompt_id: Ident) -> Response:
    """Form ``response``: ``retry`` or ``cancel``."""
    form = await read_form(request)
    response = _first(form, "response")
    what = f"Answer {response or 'nothing'} to prompt {prompt_id}"
    if response not in PROMPT_RESPONSES:
        return _answer(request, "prompt.respond", what, Invalid("Answer retry or cancel."))
    path = f"/v1/prompts/{quote(prompt_id)}/respond"
    body = {"response": response, **_reason(form)}
    return await _on_contact(request, "prompt.respond", what, path, body)


@router.post("/approvals/{approval_id}/grant")
async def grant(request: Request, approval_id: Ident) -> Response:
    form = await read_form(request)
    path = f"/v1/approvals/{quote(approval_id)}/grant"
    what = f"Approve {approval_id}"
    return await _on_contact(request, "approval.grant", what, path, _reason(form))


@router.post("/approvals/{approval_id}/deny")
async def deny(request: Request, approval_id: Ident) -> Response:
    form = await read_form(request)
    path = f"/v1/approvals/{quote(approval_id)}/deny"
    what = f"Deny {approval_id}"
    return await _on_contact(request, "approval.deny", what, path, _reason(form))


# ---------------------------------------------------------------------------- selections


@router.post("/selections/pause")
async def pause(request: Request) -> Response:
    """Form ``scid`` (one or more)."""
    form = await read_form(request)
    try:
        scids = _scids(form)
    except Invalid as exc:
        return _answer(request, "passplan.pause", "Pause", exc)
    what = f"Pause {', '.join(scids)}"
    body = {"scids": scids, **_reason(form)}
    return await _on_selection(
        request, "passplan.pause", what, method="POST", path="/v1/selections/pause", body=body
    )


@router.post("/selections/resume")
async def unpause(request: Request) -> Response:
    """Form ``scid`` (one or more)."""
    form = await read_form(request)
    try:
        scids = _scids(form)
    except Invalid as exc:
        return _answer(request, "passplan.resume", "Resume", exc)
    what = f"Resume {', '.join(scids)}"
    body = {"scids": scids, **_reason(form)}
    return await _on_selection(
        request, "passplan.resume", what, method="POST", path="/v1/selections/resume", body=body
    )


@router.post("/selections/dynamic-list-mode")
async def set_mode(request: Request) -> Response:
    """Form ``scid`` (one or more) and ``mode`` (``manual`` or ``automated``)."""
    form = await read_form(request)
    mode = _first(form, "mode")
    action = "dynamic-list-mode.set"
    try:
        if mode not in MODES:
            raise Invalid("The DynamicListMode is manual or automated.")
        scids = _scids(form)
    except Invalid as exc:
        return _answer(request, action, "Set the DynamicListMode", exc)
    what = f"Set the DynamicListMode of {', '.join(scids)} to {mode}"
    body = {"scids": scids, "mode": mode, **_reason(form)}
    return await _on_selection(
        request, action, what, method="PUT", path="/v1/selections/dynamic-list-mode", body=body
    )


# ---------------------------------------------------------------------------- dynamic lists


def _list_path(scid: str, activity_id: str | None = None) -> str:
    path = f"/v1/spacecraft/{quote(scid)}/dynamic-list"
    return path if activity_id is None else f"{path}/activities/{quote(activity_id)}"


@router.post("/spacecraft/{scid}/dynamic-list/activities")
async def add_to_list(request: Request, scid: Ident) -> Response:
    """Form ``procedure_id`` and ``position`` (optional, from 0; default the end)."""
    form = await read_form(request)
    procedure_id = _first(form, "procedure_id")
    action, what = "dynamic-list.add", f"Add {procedure_id or 'nothing'} to {scid}'s list"
    try:
        if not procedure_id:
            raise Invalid("Name the procedure to add.")
        position = _position(form, required=False)
    except Invalid as exc:
        return _answer(request, action, what, exc)
    body: dict[str, Any] = {"procedure_id": procedure_id, **_reason(form)}
    if position is not None:
        body["position"] = position

    async def apply(answer: Any) -> None:
        await _updater(request).apply_list(answer["list"])

    path = f"{_list_path(scid)}/activities"
    return await _send(
        request,
        _administrator(request),
        action,
        what,
        method="POST",
        path=path,
        body=body,
        apply=apply,
    )


@router.post("/spacecraft/{scid}/dynamic-list/activities/{activity_id}/remove")
async def remove_from_list(request: Request, scid: Ident, activity_id: Ident) -> Response:
    form = await read_form(request)
    api = _administrator(request)

    async def apply(_: Any) -> None:
        # 204: read the list again
        listed = await api.call("GET", _list_path(scid), headers=user_headers(request))
        await _updater(request).apply_list(listed)

    what = f"Remove {activity_id} from {scid}'s list"
    path = _list_path(scid, activity_id)
    return await _send(
        request,
        api,
        "dynamic-list.remove",
        what,
        method="DELETE",
        path=path,
        query=_reason(form),
        apply=apply,
    )


@router.post("/spacecraft/{scid}/dynamic-list/activities/{activity_id}/move")
async def move_in_list(request: Request, scid: Ident, activity_id: Ident) -> Response:
    """Form ``position`` (from 0, the top)."""
    form = await read_form(request)
    action = "dynamic-list.move"
    what = f"Move {activity_id} in {scid}'s list"
    try:
        position = _position(form, required=True)
    except Invalid as exc:
        return _answer(request, action, what, exc)
    what = f"Move {activity_id} to position {position} in {scid}'s list"

    async def apply(answer: Any) -> None:
        await _updater(request).apply_list(answer)

    body = {"position": position, **_reason(form)}
    path = f"{_list_path(scid, activity_id)}/move"
    return await _send(
        request,
        _administrator(request),
        action,
        what,
        method="POST",
        path=path,
        body=body,
        apply=apply,
    )
