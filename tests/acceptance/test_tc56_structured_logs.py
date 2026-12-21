"""TC-56 (REQ-905), for what exists in increment 1: every log line of every application is one
JSON object with only the fields of docs/logging.md §2, with the right types; no secret,
argument value or event body.

The test case reads the log lines from TC-62, which needs later increments. Until then it
reads everything the applications have logged so far (`docker compose logs`). Its file
sorts after the other increment-1 tests, so in a full run that includes the lines written
during TC-50 to TC-55: clock changes, outages, shutdowns and restarts.

Secrets: the resolved compose configuration gives the values of the containers' secret
environment variables (names with PASSWORD, SECRET, TOKEN or KEY) and the passwords in any
URL; none may appear in a log line. Canaries: a request body field, an Authorization
header and a query parameter carry random markers; none may appear in a log line. Messages
never quote a log line or a secret, because the repository and its issues are public.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections import Counter
from urllib.parse import urlsplit

import pytest

from support import clock, compose, config, logs
from support import http as web

pytestmark = [pytest.mark.tc("TC-56"), pytest.mark.req("REQ-905")]

SECRET_NAME = re.compile(r"PASS|SECRET|TOKEN|KEY|CREDENTIAL", re.IGNORECASE)
MIN_SECRET_LEN = 6
EVENT_BODY_MARKERS = ('"specversion"', "'specversion'")
PROBES = {"/healthz", "/readyz", "/metrics"}
PLAIN_PROBE_200 = re.compile(r"\bGET (/healthz|/readyz|/metrics)\b.*\b200\b")


def _secrets() -> dict[str, str]:
    """name -> value of every secret in the containers' environment. Never printed."""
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


@pytest.fixture(scope="module")
def canaries(stack_ready: None) -> dict[str, str]:
    """Send requests carrying markers that must never be logged, then give the applications
    a moment to write their lines."""
    marks = {
        "body": f"canary-body-{uuid.uuid4().hex}",
        "header": f"canary-token-{uuid.uuid4().hex}",
        "query": f"canary-query-{uuid.uuid4().hex}",
    }
    with web.client("sim-clock") as c:
        current = clock.get_clock(c, "sim-clock")
    # Unknown field in a request body (refused with 422): its value must not be logged.
    clock.put_clock(current.speed, current.paused, extra={"note": marks["body"]})
    clock.put_clock(config.MAX_SPEED + 1, current.paused, extra={"note": marks["body"]})
    clock.put_clock(current.speed, current.paused)  # leave the clock as it was
    for app in config.APPS:
        with web.client(app) as c:
            c.get("/v1/clock", headers={"Authorization": f"Bearer {marks['header']}"})
            c.get(f"/v1/no-such-route?token={marks['query']}")
    time.sleep(2.0)
    return marks


@pytest.fixture(scope="module")
def all_logs(canaries: dict[str, str]) -> dict[str, list[str]]:
    return {app: [line for line in compose.logs(app) if line.strip()] for app in config.APPS}


@pytest.mark.parametrize("app", config.APPS)
def test_tc56_every_line_is_ecs_json_with_logging_md_fields(
    app: str, all_logs: dict[str, list[str]], report: list[str]
) -> None:
    lines = all_logs[app]
    assert lines, f"{app} has written no log lines (at least 'application started' is expected)"
    problems: Counter[str] = Counter()
    first_bad: dict[str, int] = {}
    for number, line in enumerate(lines, start=1):
        for problem in logs.check_line(line, app):
            problems[problem] += 1
            first_bad.setdefault(problem, number)
    report.append(f"TC-56 {app}: {len(lines)} lines, {sum(problems.values())} problems")
    assert not problems, f"{app}: {len(lines)} lines checked\n" + "\n".join(
        f"{count} lines (first: line {first_bad[p]}): {p}" for p, count in problems.most_common()
    )


@pytest.mark.parametrize("app", config.APPS)
def test_tc56_no_secret_canary_or_event_body_in_logs(
    app: str, all_logs: dict[str, list[str]], canaries: dict[str, str]
) -> None:
    secrets = _secrets()
    problems: list[str] = []
    for number, line in enumerate(all_logs[app], start=1):
        for name, value in secrets.items():
            if value in line:
                problems.append(f"line {number}: contains the value of {name}")
        for kind, mark in canaries.items():
            if mark in line:
                problems.append(f"line {number}: contains the request {kind} canary")
        if any(m in line for m in EVENT_BODY_MARKERS):
            problems.append(f"line {number}: contains a CloudEvent envelope (specversion)")
    assert not problems, f"{app}:\n" + "\n".join(problems[:50])


@pytest.mark.parametrize("app", config.APPS)
def test_tc56_successful_probes_are_not_logged(app: str, all_logs: dict[str, list[str]]) -> None:
    """logging.md §3: successful /healthz, /readyz and /metrics requests aren't logged."""
    logged = []
    for number, line in enumerate(all_logs[app], start=1):
        try:
            obj = json.loads(line)
        except ValueError:
            # Not JSON (reported by the format test); still look for a plain access log line.
            if PLAIN_PROBE_200.search(line):
                logged.append(f"line {number}: plain-text probe 200")
            continue
        if not isinstance(obj, dict):
            continue
        fields = logs.flatten(obj)
        path = fields.get("url.path")
        status = fields.get("http.response.status_code")
        if path in PROBES and status == 200:
            logged.append(f"line {number}: {path} 200")
    assert not logged, f"{app}: {len(logged)} successful probe requests logged, e.g. {logged[:5]}"


# A value formatted into a message: a number (PID, port, count, version), an address or URL,
# a bracketed or quoted value. A heuristic: logging.md §2 says `message` is constant text and
# the variables go in fields, which can't be proved from outside, but these are the usual
# signs of a formatted-in value.
VARIABLE_IN_MESSAGE = {
    "number": re.compile(r"\d"),
    "URL": re.compile(r"://"),
    "bracketed value": re.compile(r"\[[^\]]*\]"),
    "quoted value": re.compile(r"'[^']*'|\"[^\"]*\""),
}
CONSTANT_MESSAGES_WITH_DIGITS: frozenset[str] = frozenset()
"""Messages known to be constant although they match a pattern above (none yet)."""


@pytest.mark.parametrize("app", config.APPS)
def test_tc56_messages_are_constant_text(
    app: str, all_logs: dict[str, list[str]], report: list[str]
) -> None:
    """logging.md §2: `message` is constant text; the variables go in fields."""
    messages: Counter[tuple[str, str]] = Counter()
    for line in all_logs[app]:
        try:
            obj = json.loads(line)
        except ValueError:
            continue  # reported by the format test
        if isinstance(obj, dict) and isinstance(obj.get("message"), str):
            messages[(str(obj.get("log.logger")), obj["message"])] += 1
    problems = [
        f"{count} lines from {logger}: message contains a {kind}: {message[:120]!r}"
        for (logger, message), count in sorted(messages.items())
        if message not in CONSTANT_MESSAGES_WITH_DIGITS
        for kind, pattern in VARIABLE_IN_MESSAGE.items()
        if pattern.search(message)
    ]
    report.append(f"TC-56 {app}: {len(messages)} distinct (logger, message) pairs")
    assert not problems, f"{app}:\n" + "\n".join(problems)
