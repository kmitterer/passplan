"""Checks of log lines against docs/logging.md §2 (fields and types) and §3 (rules)."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from support import compose

# logging.md §2.
KEYWORD = "keyword"
TEXT = "text"
DATE = "date"
LONG = "long"
KEYWORDS = "keyword-or-list"

FIELDS: dict[str, str] = {
    "@timestamp": DATE,
    "sim.time": DATE,
    "ecs.version": KEYWORD,
    "log.level": KEYWORD,
    "log.logger": KEYWORD,
    "message": TEXT,
    "service.name": KEYWORD,
    "service.version": KEYWORD,
    "service.environment": KEYWORD,
    "trace.id": KEYWORD,
    "span.id": KEYWORD,
    "event.action": KEYWORD,
    "event.outcome": KEYWORD,
    "event.reason": KEYWORD,
    "event.duration": LONG,
    "http.request.method": KEYWORD,
    "http.response.status_code": LONG,
    "url.path": KEYWORD,
    "error.type": KEYWORD,
    "error.message": TEXT,
    "error.stack_trace": TEXT,
    "user.name": KEYWORD,
    "user.roles": KEYWORDS,
}
LABELS = {
    "scid",
    "contact_id",
    "contact_execution_id",
    "activity_id",
    "task_id",
    "execution_id",
    "procedure_id",
    "prompt_id",
    "approval_id",  # logging.md §2 (b638f44)
    "cloudevent_id",
    "cloudevent_type",
    "topic",
}
ALWAYS = (
    "@timestamp",
    "ecs.version",
    "log.level",
    "log.logger",
    "message",
    "service.name",
    "service.version",
    "service.environment",
)
LEVELS = {"error", "warn", "info", "debug"}  # logging.md §3
OUTCOMES = {"success", "failure", "unknown"}  # logging.md §2

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")  # design.md §2.4
TRACE_ID = re.compile(r"^[0-9a-f]{32}$")  # W3C traceparent
SPAN_ID = re.compile(r"^[0-9a-f]{16}$")
ACTION = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)+$")  # <item>-<past verb>
CODE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")  # short code such as `time-fit`
ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")  # design.md §2.4


def flatten(obj: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Nested objects become dotted names, as Elasticsearch sees them. `details` is a
    `flattened` field and is kept whole."""
    out: dict[str, Any] = {}
    for key, value in obj.items():
        name = f"{prefix}{key}"
        if name == "details":
            out[name] = value
        elif isinstance(value, dict):
            out.update(flatten(value, name + "."))
        else:
            out[name] = value
    return out


def check_line(line: str, service: str) -> list[str]:
    """Problems with one log line, as short texts that never quote the line's values."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return ["not JSON"]
    if not isinstance(obj, dict):
        return ["not a JSON object"]
    problems: list[str] = []
    fields = flatten(obj)
    for name, value in fields.items():
        if name == "details":
            if not isinstance(value, dict):
                problems.append("details is not an object")
            continue
        if name.startswith("labels."):
            label = name.removeprefix("labels.")
            if label not in LABELS:
                problems.append(f"unknown label {name}")
            elif not isinstance(value, str):
                problems.append(f"{name} is {type(value).__name__}, not a string")
            elif not ID.match(value):
                problems.append(f"{name} is not an ID")
            continue
        kind = FIELDS.get(name)
        if kind is None:
            problems.append(f"field {name} is not in logging.md §2")
            continue
        problems += _check_type(name, kind, value)
    for name in ALWAYS:
        if name not in fields:
            problems.append(f"missing {name}")
    if fields.get("service.name") not in (None, service):
        problems.append(f"service.name is not {service}")
    if "log.level" in fields and fields["log.level"] not in LEVELS:
        problems.append(f"log.level {fields['log.level']!r} not one of {sorted(LEVELS)}")
    if "event.outcome" in fields and fields["event.outcome"] not in OUTCOMES:
        problems.append("event.outcome not success/failure/unknown")
    if isinstance(fields.get("trace.id"), str) and not TRACE_ID.match(fields["trace.id"]):
        problems.append("trace.id is not 32 lowercase hex digits")
    if isinstance(fields.get("span.id"), str) and not SPAN_ID.match(fields["span.id"]):
        problems.append("span.id is not 16 lowercase hex digits")
    if isinstance(fields.get("event.action"), str) and not ACTION.match(fields["event.action"]):
        problems.append("event.action is not <item>-<past verb>")
    if isinstance(fields.get("event.reason"), str) and not CODE.match(fields["event.reason"]):
        problems.append("event.reason is not a short code")
    return problems


def _check_type(name: str, kind: str, value: Any) -> list[str]:
    if kind == DATE:
        if not isinstance(value, str) or not TIMESTAMP.match(value):
            return [f"{name} is not RFC 3339 UTC with Z and milliseconds"]
    elif kind in (KEYWORD, TEXT):
        if not isinstance(value, str):
            return [f"{name} is {type(value).__name__}, not a string"]
    elif kind == LONG:
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{name} is {type(value).__name__}, not an integer"]
    elif kind == KEYWORDS:
        ok = isinstance(value, str) or (
            isinstance(value, list) and all(isinstance(v, str) for v in value)
        )
        if not ok:
            return [f"{name} is not a keyword or a list of keywords"]
    return []


def entries(service: str) -> list[dict[str, Any]]:
    """Every JSON log line of a compose service so far, flattened (dotted field names).
    Lines that are not JSON objects are left out (TC-56 checks those)."""
    out: list[dict[str, Any]] = []
    for line in compose.logs(service):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(flatten(obj))
    return out


def with_code(lines: list[dict[str, Any]], code: str, **labels: str) -> list[dict[str, Any]]:
    """Lines with `event.action` = `code` (design.md §6.6) that carry the given labels
    (`labels.<name>`)."""
    found = []
    for f in lines:
        if f.get("event.action") != code:
            continue
        if all(f.get(f"labels.{k}") == v for k, v in labels.items()):
            found.append(f)
    return found


# TC-56: secrets that must never be logged.
SECRET_NAME = re.compile(r"PASS|SECRET|TOKEN|KEY|CREDENTIAL", re.IGNORECASE)
MIN_SECRET_LEN = 6
EVENT_BODY_MARKERS = ('"specversion"', "'specversion'")


def secret_values() -> dict[str, str]:
    """name -> value of every secret in the containers' environment (names with PASSWORD,
    SECRET, TOKEN or KEY, and passwords in URLs), from the resolved compose configuration.
    Never printed."""
    found: dict[str, str] = {}
    for service, svc in compose.resolved_config().get("services", {}).items():
        env = svc.get("environment") or {}
        if isinstance(env, list):
            env = dict(item.split("=", 1) for item in env if "=" in item)
        for name, value in env.items():
            if not isinstance(value, str):
                continue
            if SECRET_NAME.search(name) and len(value) >= MIN_SECRET_LEN:
                found[f"{service}:{name}"] = value
            if "://" in value:
                password = urlsplit(value).password
                if password and len(password) >= MIN_SECRET_LEN:
                    found[f"{service}:{name} (password in URL)"] = password
    return found
