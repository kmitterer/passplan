"""passplan-executive's operator requests (design.md §2.3, §4.9; REQ-054, REQ-063;
event-catalog.md §2.5), from outside.

Fixed by the spec:
- routes: `POST /v1/contacts/{contact_id}/hold` and `/resume`;
  `POST /v1/contacts/{contact_id}/activities/{activity_id}/start` and `/cancel`;
  `POST /v1/prompts/{prompt_id}/respond` (`retry` or `cancel`);
  `POST /v1/approvals/{approval_id}/grant` and `/deny`; `POST /v1/selections/pause` and
  `/resume`; `PUT /v1/selections/dynamic-list-mode`;
- headers `X-Demo-User` and `X-Demo-Role` (`operator` or `ops-lead`); only the Ops Lead may
  grant or deny and pause or resume; other roles get 403;
- requests carry `reason` (optional) and, for a selection, `scids`; unknown fields are 422
  (§2.4); an `Idempotency-Key` makes a repeated request return the first answer;
- answers: 200 with the resulting state, 403 problem for a role that may not, 404 for an
  unknown ID, 409 problem when a rule refuses it, with `detail` giving the reason code; a
  refused request changes nothing and isn't recorded;
- each accepted request publishes one `passplan.operator-action.record.v1` per spacecraft on
  `passplan.operator-action.v1` (key SCID), with an `action` field; a selection's records
  share a `selection_id`.

Assumed where the spec leaves it open (all in this module, see `ASSUMED`):
- the prompt response's field is `response` (`{"response": "retry", "reason": ...}`), the
  mode's is `mode` (`{"scids": [...], "mode": "manual", "reason": ...}`); other requests
  send `{"reason": ...}` (selections add `scids`);
- the 409 `detail` is the reason code, alone or followed by a separator and more text;
- the reason codes are those §4.9 names, as `CODES` below;
- a record's `data` holds `scid`, `action`, `actor` (the `X-Demo-User`), `reason` (as sent),
  and `selection_id` for a selection; its time is the envelope's `time` (simulated);
- `GET /v1/contacts/{contact_id}` shows `held` (boolean) on an active contact (§4.6 column);
- `GET /v1/spacecraft` items carry `scid`, `passplan_mode` (`operating`/`paused`),
  `dynamic_list_mode` (`automated`/`manual`) and `schedule_version` (from telemetry).
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from support import admin, config, kafka, names, simtime

APP = names.EXECUTIVE
OPERATOR = admin.OPERATOR
OPS_LEAD = admin.OPS_LEAD
USER_OPERATOR = OPERATOR["X-Demo-User"]
USER_OPS_LEAD = OPS_LEAD["X-Demo-User"]

# §4.9's reason codes.
HELD = "held"
DOES_NOT_FIT = "does-not-fit"
CONSTRAINT_FALSE = "constraint-false"
APPROVAL_MISSING = "approval-missing"
APPROVAL_CLOSED = "approval-closed"  # a late or second decision (§4.5, BD-101)
CANCEL_PENDING = "cancel-pending"
NOT_RUNNING = "not-running"
ANOTHER_CONTACT = "another-contact-commanding"
EXPIRED_LOAD = "expired-load"
# Increment 8 (logging.md 409 codes; design.md §4.3, D-36): an operator start, or a retry
# answer, while the spacecraft's passplan is paused.
PAUSED = "paused"
CODES = {
    HELD,
    DOES_NOT_FIT,
    CONSTRAINT_FALSE,
    APPROVAL_MISSING,
    APPROVAL_CLOSED,
    CANCEL_PENDING,
    NOT_RUNNING,
    ANOTHER_CONTACT,
    EXPIRED_LOAD,
    PAUSED,
}

# event-catalog.md §2.5: the record's `action`.
A_HOLD = "contact.hold"
A_RESUME = "contact.resume"
A_START = "activity.start"
A_CANCEL = "activity.cancel"
A_RESPOND = "prompt.respond"
A_GRANT = "approval.grant"
A_DENY = "approval.deny"
A_PAUSE = "passplan.pause"
A_UNPAUSE = "passplan.resume"
A_MODE = "dynamic-list-mode.set"
ACTIONS = (
    A_HOLD,
    A_RESUME,
    A_START,
    A_CANCEL,
    A_RESPOND,
    A_GRANT,
    A_DENY,
    A_PAUSE,
    A_UNPAUSE,
    A_MODE,
)

RESPONSE_FIELD = "response"
MODE_FIELD = "mode"
SELECTION_FIELD = "selection_id"
HELD_FIELD = "held"
RECORD_WITHIN_REAL_S = 5.0  # a bound on waiting for a record, not a tolerance
# Increment 8 (design.md §4.5, BD-107): `GET /v1/spacecraft` adds `uploaded_load`
# {schedule_version, load_date, activity_id, uploaded_at}, absent before the first upload,
# next to the active `schedule_version` (telemetry). [assumed: null counts as absent]
UPLOADED_LOAD = "uploaded_load"
UPLOADED_FIELDS = ("schedule_version", "load_date", "activity_id", "uploaded_at")

ASSUMED = (
    "operator: prompt response body {response: retry|cancel, reason?}",
    "operator: dynamic-list-mode body {scids, mode: automated|manual, reason?}",
    "operator: other bodies {reason?}, selections add scids",
    "operator: 409 detail is the reason code (optionally followed by ': ' and text)",
    f"operator: reason codes {sorted(CODES)}",
    "operator: record data {scid, action, actor, reason, selection_id (selections)}; "
    "time is the envelope time",
    "operator: GET /v1/contacts/{id} has held (boolean)",
    "operator: GET /v1/spacecraft items {scid, passplan_mode, dynamic_list_mode, schedule_version}",
    f"operator (increment 8): {UPLOADED_LOAD} absent or null before the first upload",
    "operator (increment 8): 409 `paused` answers an operator start and a retry while paused",
)


def client() -> httpx.Client:
    return httpx.Client(base_url=config.base_url(APP), timeout=5.0)


def as_role(role: str, user: str | None = None) -> dict[str, str]:
    return {"X-Demo-User": user or f"verifier-{role}", "X-Demo-Role": role}


def _send(
    method: str,
    path: str,
    body: dict[str, Any],
    headers: dict[str, str] | None,
    idempotency_key: str | None,
) -> httpx.Response:
    hdrs = dict(OPERATOR if headers is None else headers)
    if idempotency_key:
        hdrs["Idempotency-Key"] = idempotency_key
    with client() as c:
        return c.request(method, path, json=body, headers=hdrs)


def _body(reason: str | None, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = dict(extra)
    if reason is not None:
        body["reason"] = reason
    return body


def hold(
    contact_id: str,
    reason: str | None = "acceptance test: hold",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send("POST", f"/v1/contacts/{contact_id}/hold", _body(reason), headers, idempotency_key)


def resume(
    contact_id: str,
    reason: str | None = "acceptance test: resume",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST", f"/v1/contacts/{contact_id}/resume", _body(reason), headers, idempotency_key
    )


def start(
    contact_id: str,
    activity_id: str,
    reason: str | None = "acceptance test: start",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST",
        f"/v1/contacts/{contact_id}/activities/{activity_id}/start",
        _body(reason),
        headers,
        idempotency_key,
    )


def cancel(
    contact_id: str,
    activity_id: str,
    reason: str | None = "acceptance test: cancel",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST",
        f"/v1/contacts/{contact_id}/activities/{activity_id}/cancel",
        _body(reason),
        headers,
        idempotency_key,
    )


def respond(
    prompt_id: str,
    response: str,
    reason: str | None = "acceptance test: respond",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    assert response in ("retry", "cancel")
    return _send(
        "POST",
        f"/v1/prompts/{prompt_id}/respond",
        _body(reason, **{RESPONSE_FIELD: response}),
        headers,
        idempotency_key,
    )


def grant(
    approval_id: str,
    reason: str | None = "acceptance test: grant",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST",
        f"/v1/approvals/{approval_id}/grant",
        _body(reason),
        OPS_LEAD if headers is None else headers,
        idempotency_key,
    )


def deny(
    approval_id: str,
    reason: str | None = "acceptance test: deny",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST",
        f"/v1/approvals/{approval_id}/deny",
        _body(reason),
        OPS_LEAD if headers is None else headers,
        idempotency_key,
    )


def pause(
    scids: list[str],
    reason: str | None = "acceptance test: pause",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    return _send(
        "POST",
        "/v1/selections/pause",
        _body(reason, scids=list(scids)),
        OPS_LEAD if headers is None else headers,
        idempotency_key,
    )


def unpause(
    scids: list[str],
    reason: str | None = "acceptance test: resume",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    """`POST /v1/selections/resume` (PassplanMode back to operating)."""
    return _send(
        "POST",
        "/v1/selections/resume",
        _body(reason, scids=list(scids)),
        OPS_LEAD if headers is None else headers,
        idempotency_key,
    )


def set_mode(
    scids: list[str],
    mode: str,
    reason: str | None = "acceptance test: dynamic-list mode",
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    assert mode in ("automated", "manual")
    return _send(
        "PUT",
        "/v1/selections/dynamic-list-mode",
        _body(reason, scids=list(scids), **{MODE_FIELD: mode}),
        headers,
        idempotency_key,
    )


# ---- answers ----


def is_problem(resp: httpx.Response) -> bool:
    return resp.headers.get("content-type", "").startswith("application/problem+json")


def code_of(resp: httpx.Response) -> str | None:
    """The reason code of a 409 problem: its `detail`, up to the first separator."""
    try:
        detail = resp.json().get("detail")
    except ValueError:
        return None
    if not isinstance(detail, str):
        return None
    m = re.match(r"^([a-z][a-z0-9-]*)", detail.strip())
    return m.group(1) if m else None


def ok_problems(resp: httpx.Response, what: str) -> list[str]:
    if resp.status_code != 200:
        return [f"{what}: HTTP {resp.status_code} {resp.text[:300]!r}, expected 200"]
    try:
        body = resp.json()
    except ValueError:
        return [f"{what}: 200 without a JSON body"]
    if not isinstance(body, dict):
        return [f"{what}: 200 body is not a JSON object"]
    return []


def refused_problems(resp: httpx.Response, code: str, what: str) -> list[str]:
    """409 problem+json whose detail gives `code` (§4.9)."""
    p: list[str] = []
    if resp.status_code != 409:
        return [f"{what}: HTTP {resp.status_code} {resp.text[:300]!r}, expected 409 {code}"]
    if not is_problem(resp):
        p.append(f"{what}: 409 is not application/problem+json")
    got = code_of(resp)
    if got != code:
        p.append(f"{what}: 409 detail gives {got!r}, expected {code!r} ({resp.text[:200]!r})")
    return p


def forbidden_problems(resp: httpx.Response, what: str) -> list[str]:
    if resp.status_code != 403:
        return [f"{what}: HTTP {resp.status_code} {resp.text[:200]!r}, expected 403"]
    if not is_problem(resp):
        return [f"{what}: 403 is not application/problem+json"]
    return []


# ---- reads ----


def spacecraft(scid: str) -> dict[str, Any] | None:
    """passplan-executive's `GET /v1/spacecraft` entry for `scid`."""
    with client() as c:
        resp = c.get("/v1/spacecraft")
    assert resp.status_code == 200, f"GET /v1/spacecraft: HTTP {resp.status_code}"
    for s in admin.collection(resp.json(), "spacecraft"):
        if isinstance(s, dict) and str(s.get("scid")) == scid:
            return s
    return None


def uploaded_load(scid: str) -> dict[str, Any] | None:
    """`scid`'s `uploaded_load` (design.md §4.5, BD-107), or None before the first upload."""
    value = (spacecraft(scid) or {}).get(UPLOADED_LOAD)
    return value if isinstance(value, dict) else None


def wait_spacecraft(scid: str, field: str, value: Any, timeout_s: float = 5.0) -> Any:
    """Poll `GET /v1/spacecraft` until `scid`'s `field` is `value`; returns the last value."""
    deadline = time.monotonic() + timeout_s
    while True:
        s = spacecraft(scid) or {}
        if s.get(field) == value or time.monotonic() > deadline:
            return s.get(field)
        time.sleep(0.2)


# ---- operator-action records ----


def records(
    tap: kafka.Tap, scid: str | None = None, action: str | None = None
) -> list[kafka.Record]:
    recs = tap.records(
        lambda r: (
            r.topic == names.OPERATOR_ACTION_TOPIC
            and r.type == names.OPERATOR_ACTION_RECORD
            and (scid is None or r.key == scid)
            and (action is None or r.data.get("action") == action)
        )
    )
    return sorted(recs, key=lambda r: (r.partition, r.offset))


def wait_records(
    tap: kafka.Tap, scid: str, action: str, count: int = 1, timeout_s: float = RECORD_WITHIN_REAL_S
) -> list[kafka.Record]:
    deadline = time.monotonic() + timeout_s
    while True:
        found = records(tap, scid, action)
        if len(found) >= count or time.monotonic() > deadline:
            return found
        time.sleep(0.05)


def record_problems(
    rec: kafka.Record,
    scid: str,
    action: str,
    actor: str,
    reason: str | None,
    at: datetime,
) -> list[str]:
    """One record: envelope, scid, action, actor, reason and time (REQ-063)."""
    where = f"{action} record for {scid}"
    p = kafka.envelope_problems(
        rec, type_=names.OPERATOR_ACTION_RECORD, source=names.EXECUTIVE, key=scid, subject=scid
    )
    d = rec.data
    if d.get("scid") != scid:
        p.append(f"{where}: scid {d.get('scid')!r}")
    if d.get("action") != action:
        p.append(f"{where}: action {d.get('action')!r}")
    if d.get("actor") != actor:
        p.append(f"{where}: actor {d.get('actor')!r}, expected {actor!r}")
    if reason is not None and d.get("reason") != reason:
        p.append(f"{where}: reason {d.get('reason')!r}, expected {reason!r}")
    t = simtime.parse(str((rec.value or {}).get("time")))
    if abs((t - at).total_seconds()) > simtime.TOLERANCE_SIM_S:
        p.append(f"{where}: time {simtime.fmt(t)}, request at {simtime.fmt(at)}")
    return p


def new_key() -> str:
    return str(uuid.uuid4())


@dataclass
class Selections:
    """SCIDs a test paused or switched to manual (fixture `selections` puts them back)."""

    paused: set[str] = field(default_factory=set)
    manual: set[str] = field(default_factory=set)


# ---- prompts (TC-26 to TC-30, TC-40) ----


def wait_prompt(seen: Any, activity_id: str, timeout_real_s: float) -> kafka.Record | None:
    """The first `passplan.task.prompt` of a task of `activity_id` (`seen` is an
    executive.Seen)."""
    deadline = time.monotonic() + timeout_real_s
    while True:
        tasks = {
            r.data.get("task_id")
            for r in seen.of(names.TASK_EXECUTE)
            if r.data.get("activity_id") == activity_id
        }
        notices = [r for r in seen.of(names.TASK_PROMPT_NOTICE) if r.data.get("task_id") in tasks]
        if notices:
            return notices[0]
        if time.monotonic() > deadline:
            return None
        time.sleep(0.05)
