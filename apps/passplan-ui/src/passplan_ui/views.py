"""The four screens, their fragments and the SSE stream (design.md §7.1).

Pages render from Redis; history, an opened contact's forecast and the spacecraft statuses
(whose expired loads depend on the time, REQ-027) are read from passplan-executive when
asked for. Element ids and ``data-`` attributes are the ones settled with the verifier
(design.md §7.1): times are RFC 3339 with milliseconds, booleans ``"true"``/``"false"``.
The operator's requests are in :mod:`passplan_ui.controls`.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from contracts import format_time, parse_time
from contracts.lists import REASON_MAX_LENGTH
from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from redis.exceptions import RedisError
from service_kit import actions
from simclock import SimClock

from passplan_ui.executive import Executive, ExecutiveError, NotFoundError
from passplan_ui.failures import failure
from passplan_ui.hub import Hub
from passplan_ui.store import UiStore
from passplan_ui.timeline import Window, build_rows
from passplan_ui.timeline import read as read_timeline

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
STATIC_DIR = HERE / "static"
TEMPLATES = Jinja2Templates(directory=HERE / "templates")
ROLES = ("operator", "ops-lead")
"""The demo roles (design.md §2.3, §7.1); the two fixed demo users are named after them."""
DEFAULT_ROLE = "operator"
USER_COOKIE = "demo_user"
ROLE_COOKIE = "demo_role"
USER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
"""A demo user's name: sent as the ``X-Demo-User`` header, at most 64 characters."""
UPCOMING_SPAN = timedelta(hours=24)
ALERTS_SHOWN = 20
FORM_MAX = 4096
ID = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"

router = APIRouter(include_in_schema=False)


def _b(value: object) -> str:
    return "true" if value else "false"


def _t(value: object) -> str:
    """A time attribute: RFC 3339 with milliseconds, or empty."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return format_time(value)
    return format_time(parse_time(str(value)))


def _hm(value: object) -> str:
    """A time as text: ``2030-01-01 01:02:03``."""
    if not value:
        return ""
    when = value if isinstance(value, datetime) else parse_time(str(value))
    return when.strftime("%Y-%m-%d %H:%M:%S")


def _hms(value: object) -> str:
    """A time of day as text: ``01:02:03`` (the timeline's rows, REQ-066)."""
    if not value:
        return ""
    when = value if isinstance(value, datetime) else parse_time(str(value))
    return when.strftime("%H:%M:%S")


def _n(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


TEMPLATES.env.filters["b"] = _b
TEMPLATES.env.filters["t"] = _t
TEMPLATES.env.filters["hm"] = _hm
TEMPLATES.env.filters["n"] = _n
TEMPLATES.env.filters["hms"] = _hms


# ---------------------------------------------------------------------------- helpers


def _state(request: Request) -> tuple[UiStore, Executive, Hub, SimClock]:
    app = request.app.state
    return app.store, app.executive, app.hub, app.runtime.clock


def role_of(request: Request) -> str:
    role = request.cookies.get(ROLE_COOKIE, DEFAULT_ROLE)
    return role if role in ROLES else DEFAULT_ROLE


def user_of(request: Request) -> str:
    """The demo user's name; by default the role's."""
    user = request.cookies.get(USER_COOKIE, "")
    return user if USER_NAME.match(user) else role_of(request)


def user_headers(request: Request) -> dict[str, str]:
    """Sent with every request made for the operator (design.md §2.3)."""
    return {"X-Demo-User": user_of(request), "X-Demo-Role": role_of(request)}


async def read_form(request: Request) -> dict[str, list[str]]:
    """A form posted by the page. Read here, which saves a dependency (python-multipart)."""
    body = (await request.body())[:FORM_MAX].decode("utf-8", "replace")
    return urllib.parse.parse_qs(body)


async def _header(request: Request) -> dict[str, Any]:
    store, _, _, clock = _state(request)
    anchor = clock.anchor
    return {
        "user": user_of(request),
        "role": role_of(request),
        "roles": ROLES,
        "reason_max": REASON_MAX_LENGTH,
        "sim_time": clock.try_now(),
        "speed": anchor.speed if anchor else None,
        "paused": anchor.paused if anchor else None,
        "prompts": await store.prompt_count(),
        "alerts": await store.alert_count(),
        "path": request.url.path,
    }


def _render(request: Request, name: str, context: dict[str, Any], status: int = 200) -> Response:
    return TEMPLATES.TemplateResponse(request, name, context, status_code=status)


def _unavailable(request: Request, what: str, exc: Exception) -> Response:
    log.warning(
        "View not loaded",
        extra={
            "event.action": actions.VIEW_NOT_LOADED,
            **failure(exc, view=what),
        },
    )
    return HTMLResponse(
        f'<!DOCTYPE html><title>passplan</title><p id="unavailable">{what} is not '
        "available right now; reload in a moment.</p>",
        status_code=503,
    )


def _upcoming_window(
    clock: SimClock, from_: datetime | None, to: datetime | None
) -> tuple[datetime | None, datetime | None]:
    now = clock.try_now()
    start = from_ if from_ is not None else now
    end = to if to is not None else (start + UPCOMING_SPAN if start is not None else None)
    return start, end


# ---------------------------------------------------------------------------- pages


@router.get("/", response_class=HTMLResponse)
async def active_page(request: Request) -> Response:
    """Every active contact, without selection (REQ-051), and the latest alerts."""
    store = _state(request)[0]
    try:
        context = {
            **await _header(request),
            "contacts": await _offered(store, await store.active()),
            "alert_list": await store.alerts(ALERTS_SHOWN),
        }
    except (RedisError, OSError) as exc:
        return _unavailable(request, "The active contacts", exc)
    return _render(request, "active.html", context)


@router.get("/active-beta", response_class=HTMLResponse)
async def timeline_page(request: Request) -> Response:
    """The contact timeline, "Active (beta)" (REQ-066): the contacts around now in one
    table, for a wall display."""
    try:
        context = {**await _header(request), **await _timeline(request)}
    except (ExecutiveError, RedisError, OSError) as exc:
        return _unavailable(request, "The contact timeline", exc)
    return _render(request, "active_beta.html", context)


@router.get("/upcoming", response_class=HTMLResponse)
async def upcoming_page(
    request: Request,
    scid: Annotated[str | None, Query(pattern=ID)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
) -> Response:
    """Upcoming contacts by AOS (default the next 24 h); no forecast (TC-42)."""
    store, _, _, clock = _state(request)
    start, end = _upcoming_window(clock, from_, to)
    try:
        context = {
            **await _header(request),
            "contacts": await store.upcoming(scid, start, end),
            "scid": scid,
            "start": start,
            "end": end,
            "query": request.url.query,
            "scids": sorted(await store.scids()),
        }
    except (RedisError, OSError) as exc:
        return _unavailable(request, "The upcoming contacts", exc)
    return _render(request, "upcoming.html", context)


@router.get("/upcoming/{contact_id}", response_class=HTMLResponse)
async def upcoming_contact_page(request: Request, contact_id: str) -> Response:
    """One upcoming contact and, loaded now, its forecast, marked as predicted."""
    try:
        contact, forecast = await _forecast_of(request, contact_id)
        context = {**await _header(request), "contact": contact, "forecast": forecast}
    except NotFoundError:
        return _render(
            request,
            "missing.html",
            {**await _header(request), "what": f"Contact {contact_id}"},
            404,
        )
    except (ExecutiveError, RedisError, OSError) as exc:
        return _unavailable(request, "The forecast", exc)
    return _render(request, "upcoming_contact.html", context)


@router.get("/spacecraft", response_class=HTMLResponse)
async def spacecraft_index(request: Request) -> Response:
    try:
        context = {**await _header(request), "spacecraft": await _statuses(request)}
    except (RedisError, OSError) as exc:
        return _unavailable(request, "The spacecraft", exc)
    return _render(request, "spacecraft_index.html", context)


@router.get("/spacecraft/{scid}", response_class=HTMLResponse)
async def spacecraft_page(request: Request, scid: str) -> Response:
    """The spacecraft's dynamic list in order, its modes and active schedule version."""
    try:
        context = {**await _header(request), **await _spacecraft(request, scid)}
    except (RedisError, OSError) as exc:
        return _unavailable(request, "The spacecraft", exc)
    return _render(request, "spacecraft.html", context)


@router.get("/history", response_class=HTMLResponse)
async def history_page(
    request: Request, scid: Annotated[str | None, Query(pattern=ID)] = None
) -> Response:
    """Completed contacts, newest first, with their grade (REQ-052)."""
    executive = _state(request)[1]
    try:
        contacts = await executive.contacts(view="history", scid=scid, user=user_headers(request))
        context = {**await _header(request), "contacts": contacts, "scid": scid}
    except (ExecutiveError, RedisError, OSError) as exc:
        return _unavailable(request, "The history", exc)
    return _render(request, "history.html", context)


@router.get("/history/{contact_id}", response_class=HTMLResponse)
async def history_contact_page(request: Request, contact_id: str) -> Response:
    """One completed contact: every task's and activity's result and reason."""
    executive = _state(request)[1]
    try:
        contact = await executive.contact(contact_id, user=user_headers(request))
        context = {**await _header(request), "contact": contact}
    except NotFoundError:
        return _render(
            request,
            "missing.html",
            {**await _header(request), "what": f"Contact {contact_id}"},
            404,
        )
    except (ExecutiveError, RedisError, OSError) as exc:
        return _unavailable(request, "The contact", exc)
    return _render(request, "history_contact.html", context)


@router.post("/user")
async def choose_user(request: Request) -> Response:
    """The demo user and role picker: ``name`` and ``role``, kept in two cookies and sent
    with every request as ``X-Demo-User`` and ``X-Demo-Role``. A name that isn't valid is
    left as it was."""
    form = await read_form(request)
    name = form.get("name", [""])[0].strip()
    role = form.get("role", [""])[0]
    back = form.get("back", ["/"])[0]
    target = back if back.startswith("/") and not back.startswith("//") else "/"
    response = RedirectResponse(target, status_code=303)
    if role in ROLES:
        response.set_cookie(ROLE_COOKIE, role, httponly=True, samesite="lax")
    if USER_NAME.match(name):
        response.set_cookie(USER_COOKIE, name, httponly=True, samesite="lax")
    return response


@router.get("/events")
async def events_stream(request: Request) -> Response:
    """Server-sent events: one per fragment that changed (design.md §7.1)."""
    hub: Hub = request.app.state.hub
    runtime = request.app.state.runtime
    return StreamingResponse(
        hub.stream(lambda: runtime.shutting_down),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------- fragments


@router.get("/fragments/clock", response_class=HTMLResponse)
async def clock_fragment(request: Request) -> Response:
    return _render(request, "_clock.html", await _header(request))


@router.get("/fragments/counts", response_class=HTMLResponse)
async def counts_fragment(request: Request) -> Response:
    return _render(request, "_counts.html", await _header(request))


@router.get("/fragments/active", response_class=HTMLResponse)
async def active_fragment(request: Request) -> Response:
    store = _state(request)[0]
    return _render(
        request, "_active.html", {"contacts": await _offered(store, await store.active())}
    )


@router.get("/fragments/contact/{contact_id}", response_class=HTMLResponse)
async def contact_fragment(request: Request, contact_id: str) -> Response:
    store = _state(request)[0]
    contact = await store.contact(contact_id)
    if contact is None or contact.get("state") != "active":
        return HTMLResponse("")
    return _render(request, "_contact.html", {"c": (await _offered(store, [contact]))[0]})


@router.get("/fragments/alerts", response_class=HTMLResponse)
async def alerts_fragment(request: Request) -> Response:
    store = _state(request)[0]
    return _render(request, "_alerts.html", {"alert_list": await store.alerts(ALERTS_SHOWN)})


@router.get("/fragments/upcoming", response_class=HTMLResponse)
async def upcoming_fragment(
    request: Request,
    scid: Annotated[str | None, Query(pattern=ID)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
) -> Response:
    store, _, _, clock = _state(request)
    start, end = _upcoming_window(clock, from_, to)
    contacts = await store.upcoming(scid, start, end)
    return _render(request, "_upcoming.html", {"contacts": contacts})


@router.get("/fragments/timeline", response_class=HTMLResponse)
async def timeline_fragment(request: Request) -> Response:
    """The timeline's table; on a failed read the page keeps what it shows (HTMX swaps no
    error answer)."""
    try:
        context = await _timeline(request)
    except (ExecutiveError, RedisError, OSError) as exc:
        return _unavailable(request, "The contact timeline", exc)
    return _render(request, "_timeline.html", context)


@router.get("/fragments/forecast/{contact_id}", response_class=HTMLResponse)
async def forecast_fragment(request: Request, contact_id: str) -> Response:
    try:
        contact, forecast = await _forecast_of(request, contact_id)
    except ExecutiveError:
        return HTMLResponse("")
    return _render(request, "_forecast.html", {"contact": contact, "forecast": forecast})


@router.get("/fragments/approvals/{contact_id}", response_class=HTMLResponse)
async def approvals_fragment(request: Request, contact_id: str) -> Response:
    """The approvals of an upcoming contact, decided before it starts (BD-101)."""
    contact = await _state(request)[0].contact(contact_id)
    if contact is None or contact.get("state") != "scheduled":
        return HTMLResponse("")
    return _render(request, "_approvals.html", {"contact": contact})


@router.get("/fragments/spacecraft/{scid}", response_class=HTMLResponse)
async def spacecraft_fragment(request: Request, scid: str) -> Response:
    return _render(request, "_spacecraft.html", await _spacecraft(request, scid))


@router.get("/fragments/spacecraft-list", response_class=HTMLResponse)
async def spacecraft_list_fragment(request: Request) -> Response:
    return _render(request, "_spacecraft_rows.html", {"spacecraft": await _statuses(request)})


# ---------------------------------------------------------------------------- reads


async def _forecast_of(
    request: Request, contact_id: str
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The contact and its part of the spacecraft's forecast: the cached forecast, or
    passplan-executive's, which is then cached for 5 min (redis-keys.md §4)."""
    store, executive, _, _ = _state(request)
    contact = await store.contact(contact_id)
    if contact is None:
        contact = await executive.contact(contact_id, user=user_headers(request))
    scid = contact["scid"]
    whole = await store.forecast(scid)
    if whole is None:
        whole = await executive.forecast(scid, user=user_headers(request))
        await store.put_forecast(scid, whole, only_cached=False)
    mine = next((c for c in whole.get("contacts", []) if c.get("contact_id") == contact_id), None)
    if mine is not None:
        mine = {**mine, "computed_at": whole.get("computed_at")}
    return contact, mine


async def _timeline(request: Request) -> dict[str, Any]:
    """The timeline's rows for the window in the query, at the simulated time now."""
    store, executive, _, clock = _state(request)
    window = Window.of(request.query_params)
    now = clock.try_now()
    context: dict[str, Any] = {"window": window, "query": request.url.query}
    if now is None:
        return {**context, "rows": [], "now": None, "now_index": 0, "counts": {}, "failed": 0}
    reads = await read_timeline(store, executive, window, now, user_headers(request))
    return {**context, **build_rows(reads, now)}


async def _statuses(request: Request) -> list[dict[str, Any]]:
    """Every spacecraft's status, read now from passplan-executive (its expired loads change
    with the time, REQ-027) and cached; the cached ones if it doesn't answer."""
    store, executive, _, _ = _state(request)
    try:
        await store.put_statuses(await executive.spacecraft())
    except ExecutiveError as exc:
        log.warning(
            "Spacecraft status not read; showing the cached one",
            extra={"event.action": actions.VIEW_NOT_LOADED, **failure(exc)},
        )
    return await store.statuses()


async def _spacecraft(request: Request, scid: str) -> dict[str, Any]:
    store = _state(request)[0]
    status = next((s for s in await _statuses(request) if s["scid"] == scid), {})
    listed = await store.dynamic_list(scid)
    return {
        "scid": scid,
        "status": status,
        "expired": set(status.get("expired_loads") or []),
        "dynamic_list": listed or {},
        "activities": (listed or {}).get("activities", []),
    }


async def _offered(store: UiStore, contacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each active contact with ``offered``: the activities its panel can start or cancel,
    its own (template, and dynamic ones that ran in it) then its spacecraft's listed dynamic
    activities, in list order (state ``listed``)."""
    lists: dict[str, list[dict[str, Any]]] = {}
    for contact in contacts:
        scid = contact["scid"]
        if scid not in lists:
            lists[scid] = ((await store.dynamic_list(scid)) or {}).get("activities", [])
        own = list(contact.get("activities") or [])
        seen = {a["activity_id"] for a in own}
        listed = [
            {**a, "kind": "dynamic", "state": "listed"}
            for a in lists[scid]
            if a["activity_id"] not in seen
        ]
        contact["offered"] = own + listed
    return contacts
