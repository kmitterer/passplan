"""passplan-administrator from outside: its HTTP API (design.md §2.3, §5.3) and the shape of
its dynamic-list events (§5.2).

Settled in design.md §5.5: reads need no role headers; edits need a non-empty `X-Demo-User`
and an `X-Demo-Role` of operator or ops-lead (else 403); unknown or retired catalog items
are 404 problem+json.

Assumptions the spec leaves open, kept here so they are easy to find and change:
- Collection GETs (`/v1/procedures`, `/v1/templates`) may return a JSON array or an object
  holding the array (under the collection's name or `items`); both are accepted.
- The add response (201) is a JSON object with `activity_id` (§5.3: "201 with the new
  activity_id").
"""

from __future__ import annotations

from typing import Any

import httpx

from support import config, names
from support.clock import RFC3339_MS_Z

APP = names.ADMINISTRATOR
OPERATOR = {"X-Demo-User": "verifier-operator", "X-Demo-Role": "operator"}
OPS_LEAD = {"X-Demo-User": "verifier-ops-lead", "X-Demo-Role": "ops-lead"}
HTTP_TIMEOUT_S = 5.0
LIST_KINDS = {"add", "remove", "move", "complete"}
SOURCES = {"mission-planning", "operator"}


def client() -> httpx.Client:
    return httpx.Client(base_url=config.base_url(APP), timeout=HTTP_TIMEOUT_S)


def _path(scid: str) -> str:
    return f"/v1/spacecraft/{scid}/dynamic-list"


def get_list_response(scid: str) -> httpx.Response:
    with client() as c:
        return c.get(_path(scid))


def get_list(scid: str) -> dict[str, Any]:
    resp = get_list_response(scid)
    assert resp.status_code == 200, f"GET {_path(scid)}: HTTP {resp.status_code}"
    body = resp.json()
    assert isinstance(body, dict), f"GET {_path(scid)} did not return a JSON object"
    return body


def add(
    scid: str,
    procedure_id: str | None,
    arguments: dict[str, Any] | None = None,
    *,
    position: int | None = None,
    reason: str | None = None,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {}
    if procedure_id is not None:
        body["procedure_id"] = procedure_id
    body["arguments"] = arguments if arguments is not None else {}
    if position is not None:
        body["position"] = position
    if reason is not None:
        body["reason"] = reason
    if extra:
        body.update(extra)
    hdrs = dict(OPERATOR if headers is None else headers)
    if idempotency_key:
        hdrs["Idempotency-Key"] = idempotency_key
    with client() as c:
        return c.post(f"{_path(scid)}/activities", json=body, headers=hdrs)


def remove(
    scid: str,
    activity_id: str,
    *,
    reason: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    params = {"reason": reason} if reason is not None else None
    with client() as c:
        return c.delete(
            f"{_path(scid)}/activities/{activity_id}",
            params=params,
            headers=OPERATOR if headers is None else headers,
        )


def move(
    scid: str,
    activity_id: str,
    position: int,
    *,
    reason: str | None = None,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"position": position}
    if reason is not None:
        body["reason"] = reason
    if extra:
        body.update(extra)
    with client() as c:
        return c.post(
            f"{_path(scid)}/activities/{activity_id}/move",
            json=body,
            headers=OPERATOR if headers is None else headers,
        )


def get(path: str) -> httpx.Response:
    with client() as c:
        return c.get(path)


def collection(body: Any, name: str) -> list[Any]:
    """The items of a collection GET (see the module docstring)."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in (name, "items"):
            if isinstance(body.get(key), list):
                return body[key]
    raise AssertionError(f"collection response is neither a list nor holds {name!r}/'items'")


def is_problem(resp: httpx.Response) -> bool:
    return resp.headers.get("content-type", "").startswith("application/problem+json")


def ids(list_body: dict[str, Any]) -> list[str]:
    return [a.get("activity_id") for a in list_body.get("activities", [])]


def find(list_body: dict[str, Any], activity_id: str) -> dict[str, Any] | None:
    for a in list_body.get("activities", []):
        if a.get("activity_id") == activity_id:
            return a
    return None


def list_body_problems(data: dict[str, Any], scid: str, where: str) -> list[str]:
    """The fields of design.md §5.2 `passplan.dynamic-list.update.v1` (also the GET body)."""
    problems: list[str] = []
    if data.get("scid") != scid:
        problems.append(f"{where}: scid {data.get('scid')!r}, expected {scid!r}")
    version = data.get("list_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        problems.append(f"{where}: list_version {version!r} is not a non-negative integer")
    acts = data.get("activities")
    if not isinstance(acts, list):
        return [*problems, f"{where}: activities is not a list"]
    seen: set[str] = set()
    for i, a in enumerate(acts):
        w = f"{where}: activities[{i}]"
        if not isinstance(a, dict):
            problems.append(f"{w} is not an object")
            continue
        for field in ("activity_id", "procedure_id"):
            if not isinstance(a.get(field), str) or not a.get(field):
                problems.append(f"{w}.{field} missing or not a string")
        if a.get("activity_id") in seen:
            problems.append(f"{w}: activity {a.get('activity_id')} listed twice")
        seen.add(a.get("activity_id"))
        if not isinstance(a.get("arguments"), dict):
            problems.append(f"{w}.arguments is not an object")
        else:
            for k, v in a["arguments"].items():
                if not isinstance(v, (str, int, float, bool)):
                    problems.append(f"{w}.arguments[{k}] is not a string, number or boolean")
        if not RFC3339_MS_Z.match(str(a.get("added_at"))):
            problems.append(f"{w}.added_at {a.get('added_at')!r} is not RFC 3339 Z with ms")
        if a.get("source") not in SOURCES:
            problems.append(f"{w}.source {a.get('source')!r} not one of {sorted(SOURCES)}")
    if version and version > 0:
        change = data.get("change")
        if not isinstance(change, dict):
            problems.append(f"{where}: change is missing or not an object")
        else:
            if change.get("kind") not in LIST_KINDS:
                problems.append(f"{where}: change.kind {change.get('kind')!r}")
            if not isinstance(change.get("activity_id"), str):
                problems.append(f"{where}: change.activity_id missing")
        if not isinstance(data.get("changed_by"), str) or not data.get("changed_by"):
            problems.append(f"{where}: changed_by missing")
    if "reason" in data and not isinstance(data["reason"], str):
        problems.append(f"{where}: reason is not a string")
    return problems
