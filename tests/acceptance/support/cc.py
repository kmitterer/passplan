"""command-control from outside (design.md §6.3, event-catalog.md §2.2).

The tests stand in for passplan-executive, which has no domain behaviour in increment 3:
they publish `passplan.task.execute.v1` and `passplan.task.cancel.v1` on `passplan.task.v1`
(key SCID, source `passplan-executive`) and read command-control's `task.begin`, `advance`,
`prompt` and `finish` from `command-control.task.v1`. Every test that does says so.

Readings of the spec used here (design.md §6.6 settles the rest):
- `traceparent` is "copied from the task.execute": the trace ID must be the same; the span ID
  may differ (a child span is ordinary tracing).
- `step` in `task.finish` is the last verified step (0 if none) for every result, cancelled
  included.
- A finish that isn't `fail` carries no `failed_step` (BD-78: "only for result fail").
- Numbers in messages use `{:g}` (`within 3 s`, `within 2.5 s`), and `log[]` entries are
  `{time, text}` (§6.6).
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from support import config, kafka, names, simtime
from support.clock import RFC3339_MS_Z

TOL_SIM_S = simtime.TOLERANCE_SIM_S  # test-cases.md §1
BEGIN_WITHIN_REAL_S = 2.0  # §6.3 step 4: task.begin follows task.execute within 2 s (real)
UNWIND_REAL_S = 2.0  # §6.3: command-control waits at most 2 s (real) for a script to unwind
# Not in the spec: the time a cancel and its finish spend in Kafka and in command-control's
# consumer, on top of the 2 s unwind limit. [assumption, reported]
MESSAGE_ALLOWANCE_REAL_S = 1.0
RF_ROUND_TRIP_REAL_S = 0.3  # §6.6 (#16): the RF round trip stays under 300 ms real
VERIFY_LIMIT_SIM_S = 30.0  # §6.3: a command is verified within 30 s
PROMPT_TEXT_MAX = 500
LOG_ENTRIES_MAX = 50
LOG_TEXT_MAX = 200
RESULTS = {"pass", "fail", "cancelled"}
STATES = {"requested", "running", "prompting", "complete"}
ABSENT = object()  # "this field must not be there"


@dataclass
class Execution:
    """One task execution the tests ask for, as passplan-executive would."""

    scid: str
    procedure_id: str
    arguments: dict[str, Any] = field(default_factory=dict)
    execution_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    activity_id: str = "zz-test-activity"
    kind: str = "dynamic"
    contact_execution_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    event: dict[str, Any] | None = None  # the task.execute as published
    published_mono: float = 0.0  # host time.monotonic() once Kafka acknowledged it
    published_sim: datetime | None = None  # sim-clock's time just before publishing
    # One trace per task, as passplan-executive keeps it: the execute and the cancel carry
    # the same trace ID (own span IDs). A cancel for an unknown execution has only its own.
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def _traced(self, event: dict[str, Any]) -> dict[str, Any]:
        event["traceparent"] = f"00-{self.trace_id}-{uuid.uuid4().hex[:16]}-01"
        return event

    def execute_event(self) -> dict[str, Any]:
        return self._traced(
            kafka.cloudevent(
                names.TASK_EXECUTE,
                names.EXECUTIVE,
                {
                    "scid": self.scid,
                    "task_id": self.task_id,
                    "execution_id": self.execution_id,
                    "procedure_id": self.procedure_id,
                    "arguments": self.arguments,
                    "activity_id": self.activity_id,
                    "kind": self.kind,
                    "contact_execution_id": self.contact_execution_id,
                },
                simtime.now_text(),
                subject=self.scid,
            )
        )

    def cancel_event(self, reason: str) -> dict[str, Any]:
        return self._traced(
            kafka.cloudevent(
                names.TASK_CANCEL,
                names.EXECUTIVE,
                {
                    "scid": self.scid,
                    "task_id": self.task_id,
                    "execution_id": self.execution_id,
                    "reason": reason,
                },
                simtime.now_text(),
                subject=self.scid,
            )
        )


def execute(exe: Execution) -> float:
    """Publish the execution's task.execute (stand-in for passplan-executive). Returns the
    host monotonic time once Kafka acknowledged it."""
    exe.published_sim = simtime.now()
    exe.event = exe.execute_event()
    kafka.publish(names.TASK_TOPIC, exe.scid, exe.event)
    exe.published_mono = time.monotonic()
    return exe.published_mono


def cancel(exe: Execution, reason: str = "zz-test cancel") -> float:
    """Publish task.cancel for the execution (stand-in). Returns host monotonic after the
    acknowledgement."""
    kafka.publish(names.TASK_TOPIC, exe.scid, exe.cancel_event(reason))
    return time.monotonic()


def send_in_order(events: list[dict[str, Any]], gap_s: float = 0.0) -> float:
    """Publish several task events in this order from one producer (same SCID: same
    partition, so command-control consumes them in this order)."""
    kafka.publish_many(names.TASK_TOPIC, [(e["data"]["scid"], e) for e in events], gap_s)
    return time.monotonic()


def tap() -> kafka.Tap:
    """A tap on everything command-control publishes about executions."""
    return kafka.Tap(names.CC_TASK_TOPIC, names.UPLINK_TOPIC)


def of(exe: Execution, type_: str | None = None):
    def pred(r: kafka.Record) -> bool:
        return (
            r.topic == names.CC_TASK_TOPIC
            and r.data.get("execution_id") == exe.execution_id
            and (type_ is None or r.type == type_)
        )

    return pred


def events(t: kafka.Tap, exe: Execution) -> list[kafka.Record]:
    """command-control's task events for the execution, in the order it published them (one
    SCID, one partition)."""
    return sorted(t.records(of(exe)), key=lambda r: (r.partition, r.offset))


def uplinks(t: kafka.Tap, exe: Execution) -> list[kafka.Record]:
    return sorted(
        t.records(
            lambda r: (
                r.topic == names.UPLINK_TOPIC and r.data.get("execution_id") == exe.execution_id
            )
        ),
        key=lambda r: (r.partition, r.offset),
    )


def round_trip_s(t: kafka.Tap, exe: Execution) -> float | None:
    """The RF round trip of an execution whose step 1 is a send acknowledged at once (§6.6,
    #16), in real seconds, from the Kafka timestamps command-control gives its records: from
    its uplink to the first task event after it (the step's `task.advance`, or the
    `task.finish` of a rejected step). Both are stamped by command-control, so the test's own
    consumer latency doesn't count. `None` without an uplink or a later event."""
    ups = uplinks(t, exe)
    if not ups:
        return None
    sent = ups[0].timestamp_ms
    after = sorted(
        r.timestamp_ms
        for r in events(t, exe)
        if r.type in (names.TASK_ADVANCE, names.TASK_FINISH) and r.timestamp_ms >= sent
    )
    return (after[0] - sent) / 1000 if after else None


def wait_finish(t: kafka.Tap, exe: Execution, timeout_s: float) -> kafka.Record | None:
    return t.first(of(exe, names.TASK_FINISH), timeout_s)


def wait_type(t: kafka.Tap, exe: Execution, type_: str, timeout_s: float) -> kafka.Record | None:
    return t.first(of(exe, type_), timeout_s)


def sim_time(rec: kafka.Record) -> datetime:
    """The event's simulated time (envelope `time`, design.md §2.1)."""
    return simtime.parse(str((rec.value or {}).get("time")))


def gap_s(a: kafka.Record, b: kafka.Record) -> float:
    return (sim_time(b) - sim_time(a)).total_seconds()


def not_met(timeout: float) -> re.Pattern[str]:
    """`condition not met within <t> s` (§6.3), the number in `{:g}` format (§6.6)."""
    return re.compile(rf"^{re.escape(f'condition not met within {timeout:g} s')}$")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _uuid(v: Any) -> bool:
    try:
        uuid.UUID(str(v))
    except ValueError:
        return False
    return True


def event_problems(rec: kafka.Record, exe: Execution) -> list[str]:
    """Envelope and payload of one of command-control's task events (§6.3 table, §2.1,
    §2.4)."""
    where = f"{rec.type} of {exe.execution_id[:8]}"
    if rec.type not in names.CC_TASK_TYPES:
        return [f"{rec.describe()}: unexpected type"]
    problems = kafka.envelope_problems(
        rec, type_=str(rec.type), source=names.COMMAND_CONTROL, key=exe.scid, subject=exe.scid
    )
    tp = str((rec.value or {}).get("traceparent", "")).split("-")
    if len(tp) != 4 or tp[1] != exe.trace_id:
        problems.append(f"{where}: traceparent does not carry the task's trace ID")
    d = rec.data
    for k in ("scid", "task_id", "execution_id"):
        if d.get(k) != getattr(exe, k):
            problems.append(f"{where}: {k} {d.get(k)!r}, expected {getattr(exe, k)!r}")
    if rec.type == names.TASK_BEGIN:
        if not _is_int(d.get("step_count")) or d["step_count"] < 1:
            problems.append(f"{where}: step_count {d.get('step_count')!r}")
    elif rec.type == names.TASK_ADVANCE:
        for k in ("step", "step_count"):
            if not _is_int(d.get(k)) or d[k] < 1:
                problems.append(f"{where}: {k} {d.get(k)!r}")
    elif rec.type == names.TASK_PROMPT:
        if not _uuid(d.get("prompt_id")):
            problems.append(f"{where}: prompt_id {d.get('prompt_id')!r} is not a UUID")
        text = d.get("text")
        if not isinstance(text, str) or not text or len(text) > PROMPT_TEXT_MAX:
            problems.append(f"{where}: text is not 1 to {PROMPT_TEXT_MAX} characters")
        if "failed_step" in d and (not _is_int(d["failed_step"]) or d["failed_step"] < 1):
            problems.append(f"{where}: failed_step {d['failed_step']!r}")
    elif rec.type == names.TASK_FINISH:
        if d.get("result") not in RESULTS:
            problems.append(f"{where}: result {d.get('result')!r}")
        if not _is_int(d.get("step")) or d["step"] < 0:
            problems.append(f"{where}: step {d.get('step')!r} is not an integer >= 0")
        if not isinstance(d.get("message"), str):
            problems.append(f"{where}: message missing")
        if "failed_step" in d and d.get("result") != "fail":
            problems.append(f"{where}: failed_step on a {d.get('result')} finish (BD-78)")
    return problems


def _match(expected: Any, got: Any) -> bool:
    if isinstance(expected, re.Pattern):
        return isinstance(got, str) and bool(expected.match(got))
    return expected == got


def lifecycle_problems(
    recs: list[kafka.Record],
    exe: Execution,
    *,
    result: str,
    message: str | re.Pattern[str],
    step: int,
    failed_step: int | object = ABSENT,
    step_count: int | None,
    advances: list[int] | None = None,
    prompts: int = 0,
) -> list[str]:
    """The whole run of one execution as §6.3 says it must be: one `task.begin` with
    `step_count` first (none if `step_count` is None), `task.advance` for exactly the
    verified steps in `advances`, `prompts` prompts, and one `task.finish` last."""
    problems = [p for r in recs for p in event_problems(r, exe)]
    types = [r.type for r in recs]
    begins = [r for r in recs if r.type == names.TASK_BEGIN]
    finishes = [r for r in recs if r.type == names.TASK_FINISH]
    if step_count is None:
        if begins:
            problems.append(f"task.begin published, expected none: {types}")
    elif len(begins) != 1 or types[0] != names.TASK_BEGIN:
        problems.append(f"expected one task.begin first: {types}")
    elif begins[0].data.get("step_count") != step_count:
        problems.append(f"step_count {begins[0].data.get('step_count')}, expected {step_count}")
    if advances is not None:
        got = [r.data.get("step") for r in recs if r.type == names.TASK_ADVANCE]
        if got != advances:
            problems.append(f"task.advance steps {got}, expected {advances}")
        bad = [
            r.data.get("step_count")
            for r in recs
            if r.type == names.TASK_ADVANCE and r.data.get("step_count") != step_count
        ]
        if bad:
            problems.append(f"task.advance step_count {bad}, expected {step_count}")
    n_prompts = types.count(names.TASK_PROMPT)
    if n_prompts != prompts:
        problems.append(f"{n_prompts} task.prompt, expected {prompts}")
    if len(finishes) != 1:
        return [*problems, f"{len(finishes)} task.finish, expected exactly one: {types}"]
    if types[-1] != names.TASK_FINISH:
        problems.append(f"task.finish is not the last event: {types}")
    d = finishes[0].data
    if d.get("result") != result:
        problems.append(f"result {d.get('result')!r}, expected {result!r}")
    if not _match(message, d.get("message")):
        problems.append(f"message {d.get('message')!r}, expected {message!r}")
    if d.get("step") != step:
        problems.append(f"step {d.get('step')!r}, expected {step}")
    if failed_step is ABSENT:
        if "failed_step" in d:
            problems.append(f"failed_step {d['failed_step']!r}, expected none")
    elif d.get("failed_step") != failed_step:
        problems.append(f"failed_step {d.get('failed_step')!r}, expected {failed_step}")
    return [f"{exe.procedure_id} ({exe.execution_id[:8]}): {p}" for p in problems]


# ---- GET /v1/executions/{execution_id} (§6.3 API) ----


def client() -> httpx.Client:
    return httpx.Client(base_url=config.base_url(names.COMMAND_CONTROL), timeout=5.0)


def get_execution(execution_id: str) -> httpx.Response:
    with client() as c:
        return c.get(f"/v1/executions/{execution_id}")


def log_texts(body: dict[str, Any]) -> list[str]:
    """The texts of the record's `log[]`; each entry is `{time, text}` (§6.6)."""
    return [str(e.get("text")) for e in body.get("log") or [] if isinstance(e, dict)]


def log_entry_problems(body: dict[str, Any]) -> list[str]:
    p: list[str] = []
    for i, e in enumerate(body.get("log") or []):
        if not isinstance(e, dict) or set(e) != {"time", "text"}:
            p.append(f"log[{i}] {e!r}: expected {{time, text}}")
        elif not simtime_ok(e["time"]) or not isinstance(e["text"], str):
            p.append(f"log[{i}]: time {e['time']!r}, text {e['text']!r}")
    return p


def record_problems(
    body: Any,
    exe: Execution,
    *,
    state: str,
    result: str | None = None,
    step: int | None = None,
    step_count: int | None = None,
    failed_step: int | object = ABSENT,
    message: str | re.Pattern[str] | None = None,
    prompt_id: str | None = None,
) -> list[str]:
    """The execution record (§6.3 API): its fields for the given state; fields without a
    value are left out (and never null, §2.4)."""
    if not isinstance(body, dict):
        return ["GET /v1/executions/{id} did not return a JSON object"]
    p: list[str] = []
    expect = {
        "execution_id": exe.execution_id,
        "task_id": exe.task_id,
        "scid": exe.scid,
        "procedure_id": exe.procedure_id,
        "state": state,
    }
    for k, v in expect.items():
        if body.get(k) != v:
            p.append(f"{k} {body.get(k)!r}, expected {v!r}")
    if body.get("arguments") != exe.arguments:
        p.append(f"arguments {body.get('arguments')!r}, expected {exe.arguments!r}")
    p += [f"{k} is null (§2.4: left out)" for k, v in body.items() if v is None]
    if not isinstance(body.get("log", []), list):
        p.append("log is not a list")
    else:
        p += log_entry_problems(body)
    for k in ("requested_at", "finished_at"):
        if k in body and not simtime_ok(body[k]):
            p.append(f"{k} {body[k]!r} is not RFC 3339 UTC with Z and ms")
    if "requested_at" not in body:
        p.append("requested_at missing")
    if state == "complete":
        for k in ("result", "finished_at", "message"):
            if k not in body:
                p.append(f"{k} missing on a complete execution")
        if result is not None and body.get("result") != result:
            p.append(f"result {body.get('result')!r}, expected {result!r}")
        if message is not None and not _match(message, body.get("message")):
            p.append(f"message {body.get('message')!r}, expected {message!r}")
        if failed_step is ABSENT:
            if "failed_step" in body:
                p.append(f"failed_step {body['failed_step']!r}, expected none")
        elif body.get("failed_step") != failed_step:
            p.append(f"failed_step {body.get('failed_step')!r}, expected {failed_step}")
        if (
            "requested_at" in body
            and "finished_at" in body
            and simtime_ok(body["requested_at"])
            and simtime_ok(body["finished_at"])
            and simtime.parse(body["finished_at"]) < simtime.parse(body["requested_at"])
        ):
            p.append("finished_at is before requested_at")
    else:
        for k in ("result", "finished_at", "failed_step"):
            if k in body:
                p.append(f"{k} present while {state}")
    if state == "prompting":
        pr = body.get("prompt")
        if not isinstance(pr, dict) or not pr.get("text") or not pr.get("prompt_id"):
            p.append(f"prompt {pr!r}: expected {{prompt_id, text}} while prompting")
        elif prompt_id is not None and pr.get("prompt_id") != prompt_id:
            p.append(f"prompt.prompt_id {pr.get('prompt_id')!r}, expected {prompt_id!r}")
    elif "prompt" in body:
        p.append(f"prompt present while {state}")
    if step is not None and body.get("step") != step:
        p.append(f"step {body.get('step')!r}, expected {step}")
    if step_count is not None and body.get("step_count") != step_count:
        p.append(f"step_count {body.get('step_count')!r}, expected {step_count}")
    return [f"GET /v1/executions/{exe.execution_id[:8]}…: {x}" for x in p]


def simtime_ok(text: Any) -> bool:
    return isinstance(text, str) and bool(RFC3339_MS_Z.match(text))
