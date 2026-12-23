"""passplan-executive from outside (design.md §2.3, §4; event-catalog.md §2.2 to §2.4).

How the tests drive it, as the system does (design.md §4.8, test-cases.md §1):
- **Contacts** come from Mission Planning's real schedules (TC-01, TC-11) or from stand-in
  snapshots for SCIDs of the tests' own (`zz-test-…`, support/rf.py), published on Mission
  Planning's topic as Mission Planning would. A stand-in SCID is outside the scenario, so
  its contacts touch no real spacecraft, and each test ends with an empty snapshot, which
  cancels what is left (REQ-003).
- **Templates** of the tests' own (`zz-test-ex-…`, `Template`) are written into the mounted
  `content/` folder; passplan-administrator publishes them (§5.1) and passplan-executive
  keeps its copy (REQ-007). The tests wait for the `template.update` before they publish a
  contact of that type.
- **Procedures** of the tests' own (`ExecProcedures`), written once per session. Their
  scripts sleep `sleep_s` (simulated, an argument; default 1 s) and then send `GEP_CHECK`,
  which command-control's ground-equipment mock verifies at once (§6.3), so they pass for
  any SCID without the RF path. What passplan-executive uses is what each declares: scope,
  expected duration, constraints. The demo's ground procedures (`gep-check`,
  `archive-telemetry`) pass for any SCID too, so the templates use them where they can.
- **Dynamic lists** through passplan-administrator's API (§5.3).
- **Telemetry** for a stand-in SCID (TC-15 only): `state_report`, published as
  command-control publishes `spacecraft-state.report` (§6.3). The tests' SCIDs have no
  vehicle in the spacecraft emulator, so nothing else reports their state. [stand-in]
- **Results** are read from passplan-executive's events (§2.3, §2.4) and, where no event
  shows them (a scheduled or a cancelled contact, an activity's planned time), from its read
  routes.

Response shapes (design.md §4.8, "Settled with the verifier"):
- `GET /v1/contacts?view=…&scid=…` returns `{"contacts": [...]}`; `view=upcoming` lists every
  contact execution in state `scheduled`.
- A contact (in the list and from `GET /v1/contacts/{contact_id}`) has `scid`,
  `contact_id`, `contact_execution_id`, `contact_type`, `antenna`, `aos`, `los`, `start_at`
  (AOS - 2 min), `stop_at` (LOS + 2 min), `state` (`scheduled`, `active`, `complete`,
  `rejected`, `cancelled`), `result` and `reason`. A contact left out of a new schedule stays
  readable as `cancelled`, `reason` `schedule-replaced`, with `cancelled_at`.
- `GET /v1/contacts/{contact_id}` adds `dynamic_window` {`start`, `end`}, `activities`
  [{`activity_id`, `kind`, `procedure_id`, `arguments`, `earliest_start`,
  `expected_duration_s`, `state`, `result`, `reason`}] and `tasks`.
- Time fit: `now + expected_duration_s + 5 s <= bound` (REQ-022).
"""

from __future__ import annotations

import textwrap
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx

from support import admin, config, content, kafka, names, rf, simtime

APP = names.EXECUTIVE
TOL_S = simtime.TOLERANCE_SIM_S  # test-cases.md §1: 2 s simulated
START_OFFSET = timedelta(minutes=-2)  # REQ-036, BD-11: contact.start at AOS - 2 min
STOP_OFFSET = timedelta(minutes=2)  # contact.stop at LOS + 2 min
STATES = {"scheduled", "active", "complete", "rejected", "cancelled"}  # ContactExecutionStates
RESULTS = {"pass", "fail", "cancelled"}
FIT_MARGIN_S = 5.0  # REQ-022, design.md §4.8
GRADES = {"pass", "fail", "skipped"}
SETTLE_REAL_S = 2.0  # after an event reaches the host, for passplan-executive to apply it
PUBLISHED_WITHIN_S = 30.0  # real: passplan-administrator reads content/ every 2 s (§5.1)
# Every topic passplan-executive publishes on that increment 4 uses (event-catalog.md §3).
TOPICS = (names.CONTACT_TOPIC, names.TASK_TOPIC, names.ALERT_TOPIC, names.ACTIVITY_TOPIC)


# ---- HTTP (design.md §2.3) ----


def client() -> httpx.Client:
    return httpx.Client(base_url=config.base_url(APP), timeout=5.0)


def get_contacts(view: str, scid: str | None = None) -> httpx.Response:
    params = {"view": view}
    if scid is not None:
        params["scid"] = scid
    with client() as c:
        return c.get("/v1/contacts", params=params)


def contacts(view: str, scid: str | None = None) -> list[dict[str, Any]]:
    resp = get_contacts(view, scid)
    assert resp.status_code == 200, (
        f"passplan-executive GET /v1/contacts?view={view}&scid={scid}: HTTP {resp.status_code}"
    )
    return [x for x in admin.collection(resp.json(), "contacts") if isinstance(x, dict)]


def get_contact(contact_id: str) -> httpx.Response:
    with client() as c:
        return c.get(f"/v1/contacts/{contact_id}")


def contact(contact_id: str) -> dict[str, Any] | None:
    """The contact execution, or None if passplan-executive answers 404."""
    resp = get_contact(contact_id)
    if resp.status_code == 404:
        return None
    assert resp.status_code == 200, f"GET /v1/contacts/{contact_id}: HTTP {resp.status_code}"
    body = resp.json()
    assert isinstance(body, dict), f"GET /v1/contacts/{contact_id} is not a JSON object"
    return body


def wait_contact(
    contact_id: str, ok: Callable[[dict[str, Any] | None], bool], timeout_s: float
) -> tuple[bool, dict[str, Any] | None]:
    """Poll `GET /v1/contacts/{contact_id}` until `ok(body)` (body None for 404)."""
    deadline = time.monotonic() + timeout_s
    while True:
        body = contact(contact_id)
        if ok(body):
            return True, body
        if time.monotonic() > deadline:
            return False, body
        time.sleep(0.2)


def state_of(body: dict[str, Any] | None) -> str | None:
    return None if body is None else body.get("state")


def post_fault(body: dict[str, Any]) -> httpx.Response:
    """design.md §4.8: the TC-45 fault hook."""
    with client() as c:
        return c.post("/v1/faults", json=body)


def get_spacecraft() -> httpx.Response:
    with client() as c:
        return c.get("/v1/spacecraft")


# ---- the tests' procedures ----

_HEADER = '"""Temporary procedure written by the acceptance tests (passplan-executive)."""\n\n'

WORK = _HEADER + textwrap.dedent(
    """
    STEPS = 1


    async def run(ctx, args):
        await ctx.sleep(float(args.get("sleep_s", 1)))
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")

# Doesn't unwind when cancelled: command-control finishes it as cancelled only after its 2 s
# (real) unwind limit (§6.3), which leaves time for a pass to be reported first (TC-17). The
# `finally` waits in real time with asyncio: `ctx.sleep` raises at once in a cancelled
# execution. 10 s real outlasts the limit and doesn't leave the script running for long.
STUBBORN = _HEADER + textwrap.dedent(
    """
    import asyncio

    STEPS = 1


    async def run(ctx, args):
        try:
            await ctx.sleep(float(args.get("sleep_s", 3600)))
        finally:
            await asyncio.sleep(10)
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")


# Increment 5 (design.md §4.8): the watchdog, prompts and the UI's step progress.
PROMPT_TEXT = "Acceptance test prompt: carry on?"
FAILED_PROMPT_TEXT = "Acceptance test prompt after a failed step: carry on?"
NEVER = "zz_never == 1"  # a condition that never holds: no telemetry has that name (§6.3)

# Step 1 at once, then quiet for `sleep_s` (simulated; default an hour), then step 2: no
# progress meanwhile, so the watchdog flags it after 30 s (REQ-031).
PAUSE = _HEADER + textwrap.dedent(
    """
    STEPS = 2


    async def run(ctx, args):
        await ctx.send("GEP_CHECK")
        await ctx.sleep(float(args.get("sleep_s", 3600)))
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")

# Step 1, then a prompt (never answered in increment 5: the task waits for its bound).
PROMPT = _HEADER + textwrap.dedent(
    f"""
    STEPS = 2


    async def run(ctx, args):
        await ctx.send("GEP_CHECK")
        await ctx.prompt({PROMPT_TEXT!r})
    """
).lstrip("\n")

# Step 1 fails (its condition never holds within 1 s), then a prompt: `failed_step` 1.
FAILED_PROMPT = _HEADER + textwrap.dedent(
    f"""
    STEPS = 2


    async def run(ctx, args):
        try:
            await ctx.wait_for({NEVER!r}, 1)
        except ctx.StepFailed:
            await ctx.prompt({FAILED_PROMPT_TEXT!r})
    """
).lstrip("\n")

# Step 1 fails and isn't caught: `task.finish` fail, `failed_step` 1, message
# "condition not met within 1 s" (§6.3).
FAIL = _HEADER + textwrap.dedent(
    f"""
    STEPS = 1


    async def run(ctx, args):
        await ctx.wait_for({NEVER!r}, 1)
    """
).lstrip("\n")

# Five steps, `sleep_s` (default 15 s simulated, under the watchdog's 30 s) apart.
STEP_COUNT = 5
STEPS5 = _HEADER + textwrap.dedent(
    f"""
    STEPS = {STEP_COUNT}


    async def run(ctx, args):
        for i in range(STEPS):
            if i:
                await ctx.sleep(float(args.get("sleep_s", 15)))
            await ctx.send("GEP_CHECK")
    """
).lstrip("\n")


# Increment 6.
# Progress for ever: a step every `sleep_s` (default 10 s simulated, under the watchdog's
# 30 s) until it is cancelled, so it is never stalled while it runs (TC-25).
TICK = _HEADER + textwrap.dedent(
    """
    STEPS = 1000


    async def run(ctx, args):
        while True:
            await ctx.send("GEP_CHECK")
            await ctx.sleep(float(args.get("sleep_s", 10)))
    """
).lstrip("\n")

# Increment 7 (TC-62): as TICK, but a cancel takes 5 s (simulated) to unwind, so the cancel
# stays pending a while; it is never stalled while it runs.
TICK_SLOW_CANCEL = _HEADER + textwrap.dedent(
    """
    STEPS = 1000


    async def run(ctx, args):
        try:
            while True:
                await ctx.send("GEP_CHECK")
                await ctx.sleep(float(args.get("sleep_s", 10)))
        finally:
            await ctx.sleep(5)
    """
).lstrip("\n")

# As WORK, but a cancel takes 5 s (simulated) to unwind, so the execution's `task.finish`
# comes visibly after the `task.cancel` (TC-26). At 10x that is 0.5 s real, within
# command-control's 2 s (real) unwind limit (§6.3).
SLOW_CANCEL = _HEADER + textwrap.dedent(
    """
    STEPS = 1


    async def run(ctx, args):
        done = False
        try:
            await ctx.sleep(float(args.get("sleep_s", 1)))
            await ctx.send("GEP_CHECK")
            done = True
        finally:
            if not done:
                await ctx.sleep(5)
    """
).lstrip("\n")


# Increment 6, TC-63 (REQ-064): catches the cancellation and keeps running. `ctx.sleep`
# raises at once in a cancelled execution, so it carries on with asyncio and swallows every
# further cancel, for `linger_real_s` (real), then tries a command. command-control must
# still finish the execution as cancelled within 2 s (real) of `task.cancel` (§6.3, the
# cancel guarantee) and publish nothing for it afterwards. Not the `ignore-cancel` fault.
IGNORER = _HEADER + textwrap.dedent(
    """
    import asyncio

    STEPS = 1


    async def run(ctx, args):
        try:
            await ctx.sleep(float(args.get("sleep_s", 3600)))
        except BaseException:
            pass
        loop = asyncio.get_running_loop()
        end = loop.time() + float(args.get("linger_real_s", 20))
        while loop.time() < end:
            try:
                await asyncio.sleep(0.5)
            except BaseException:
                pass
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")


# Increment 8 (#35, BD-104, design.md §6.3 "How an execution ends"): three ways a script
# fails with no `failed_step`, seen from passplan-executive's side.
# `run` returns after one of two declared steps: `ended after step 1 of 2`.
ENDS_EARLY = _HEADER + textwrap.dedent(
    """
    STEPS = 2


    async def run(ctx, args):
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")

# A second step though STEPS is 1: `more steps than STEPS`.
OVERRUNS = _HEADER + textwrap.dedent(
    """
    STEPS = 1


    async def run(ctx, args):
        await ctx.send("GEP_CHECK")
        await ctx.send("GEP_CHECK")
    """
).lstrip("\n")

# An exception of the script's own after step 1: `script error: ZzTestExecBoom`.
RAISES = _HEADER + textwrap.dedent(
    """
    STEPS = 2


    class ZzTestExecBoom(Exception):
        pass


    async def run(ctx, args):
        await ctx.send("GEP_CHECK")
        raise ZzTestExecBoom("acceptance test")
    """
).lstrip("\n")


@dataclass(frozen=True)
class ProcSpec:
    scope: str
    expected_duration_s: float
    constraints: tuple[str, ...] = ()
    script: str = WORK
    hazardous: bool = False


CONSTRAINT = "battery_soc >= 20"  # TC-15, the grammar of design.md §4.4

PROCS: dict[str, ProcSpec] = {
    "gnd": ProcSpec("ground", 10),
    "sc": ProcSpec("spacecraft", 10),
    "sc20": ProcSpec("spacecraft", 20),
    "long": ProcSpec("spacecraft", 600),
    "con": ProcSpec("spacecraft", 10, (CONSTRAINT,)),
    "stubborn": ProcSpec("spacecraft", 10, script=STUBBORN),
    # increment 5
    "pause": ProcSpec("spacecraft", 60, script=PAUSE),
    "prompt": ProcSpec("spacecraft", 20, script=PROMPT),
    "fprompt": ProcSpec("spacecraft", 20, script=FAILED_PROMPT),
    "fail": ProcSpec("spacecraft", 10, script=FAIL),
    "steps": ProcSpec("spacecraft", 120, script=STEPS5),
    # increment 6
    "tick": ProcSpec("spacecraft", 20, script=TICK),
    "slowc": ProcSpec("spacecraft", 20, script=SLOW_CANCEL),
    "haz": ProcSpec("spacecraft", 10, hazardous=True),
    "hazcon": ProcSpec("spacecraft", 10, (CONSTRAINT,), hazardous=True),  # TC-64
    "ignorer": ProcSpec("spacecraft", 20, script=IGNORER),  # TC-63
    # increment 7
    "tickc": ProcSpec("spacecraft", 20, script=TICK_SLOW_CANCEL),
    # increment 8 (#35)
    "early": ProcSpec("spacecraft", 10, script=ENDS_EARLY),
    "over": ProcSpec("spacecraft", 10, script=OVERRUNS),
    "boom": ProcSpec("spacecraft", 10, script=RAISES),
}


class ExecProcedures:
    """The session's procedures for passplan-executive's tests: `ids[kind]`."""

    def __init__(self) -> None:
        session = uuid.uuid4().hex[:6]
        self.ids = {kind: f"{content.TEST_PREFIX}ex-{kind}-{session}" for kind in PROCS}

    def __getitem__(self, kind: str) -> str:
        return self.ids[kind]

    def spec(self, procedure_id: str) -> ProcSpec | None:
        for kind, pid in self.ids.items():
            if pid == procedure_id:
                return PROCS[kind]
        return None

    def write(self) -> None:
        for kind, pid in self.ids.items():
            spec = PROCS[kind]
            meta = content.procedure_meta(
                pid,
                description=f"Acceptance test (passplan-executive): {kind}",
                scope=spec.scope,
                arguments=["sleep_s"],
                constraints=list(spec.constraints),
                expected_duration_s=spec.expected_duration_s,
                hazardous=spec.hazardous,
            )
            content.write_procedure(pid, meta=meta, script=spec.script)

    def wait_served(self) -> None:
        """Until passplan-administrator serves every procedure and script as written, then
        a moment for passplan-executive to take the `procedure.update` events."""
        deadline = time.monotonic() + PUBLISHED_WITHIN_S
        pending = dict(self.ids)
        while pending:
            for kind, pid in list(pending.items()):
                meta = admin.get(f"/v1/procedures/{pid}")
                script = admin.get(f"/v1/procedures/{pid}/script")
                if (
                    meta.status_code == 200
                    and script.status_code == 200
                    and script.text.replace("\r\n", "\n") == PROCS[kind].script
                ):
                    del pending[kind]
            if pending and time.monotonic() > deadline:
                raise AssertionError(
                    f"passplan-administrator does not serve {sorted(pending)} "
                    f"within {PUBLISHED_WITHIN_S:.0f} s"
                )
            if pending:
                time.sleep(0.5)
        time.sleep(SETTLE_REAL_S)

    def remove(self) -> None:
        for pid in self.ids.values():
            content.remove_procedure(pid)


# ---- templates ----


@dataclass(frozen=True)
class Act:
    """One template activity (design.md §5.1)."""

    activity_id: str
    procedure_id: str
    ref: str  # "aos" or "los"; also its phase (BD-48)
    offset_s: float
    arguments: dict[str, Any] = field(default_factory=dict)

    def at(self, c: rf.Contact) -> datetime:
        return (c.aos if self.ref == "aos" else c.los) + timedelta(seconds=self.offset_s)

    def as_dict(self) -> dict[str, Any]:
        return {
            "activity_id": self.activity_id,
            "procedure_id": self.procedure_id,
            "arguments": dict(self.arguments),
            "earliest_start": {"ref": self.ref, "offset_s": self.offset_s},
        }


@dataclass
class Template:
    contact_type: str
    acts: list[Act]
    window: tuple[tuple[str, float], tuple[str, float]] = (("aos", 60), ("los", -60))
    version: int = 1

    def body(self) -> dict[str, Any]:
        (sr, so), (er, eo) = self.window
        return {
            "contact_type": self.contact_type,
            "version": self.version,
            "description": "Acceptance-test template for passplan-executive (temporary)",
            "activities": [a.as_dict() for a in self.acts],
            "dynamic_window": {
                "start": {"ref": sr, "offset_s": so},
                "end": {"ref": er, "offset_s": eo},
            },
        }

    def act(self, activity_id: str) -> Act:
        return next(a for a in self.acts if a.activity_id == activity_id)

    def window_of(self, c: rf.Contact) -> tuple[datetime, datetime]:
        (sr, so), (er, eo) = self.window
        start = (c.aos if sr == "aos" else c.los) + timedelta(seconds=so)
        end = (c.aos if er == "aos" else c.los) + timedelta(seconds=eo)
        return start, end

    @classmethod
    def from_catalog(cls, body: dict[str, Any]) -> Template:
        """A template as passplan-administrator serves it (design.md §5.2 fields)."""
        acts = [
            Act(
                str(a["activity_id"]),
                str(a["procedure_id"]),
                str(a["earliest_start"]["ref"]),
                float(a["earliest_start"]["offset_s"]),
                dict(a.get("arguments") or {}),
            )
            for a in body["activities"]
        ]
        w = body["dynamic_window"]
        window = (
            (str(w["start"]["ref"]), float(w["start"]["offset_s"])),
            (str(w["end"]["ref"]), float(w["end"]["offset_s"])),
        )
        return cls(str(body["contact_type"]), acts, window, int(body.get("version", 1)))


def catalog_template(contact_type: str) -> Template:
    resp = admin.get(f"/v1/templates/{contact_type}")
    assert resp.status_code == 200, f"GET /v1/templates/{contact_type}: HTTP {resp.status_code}"
    return Template.from_catalog(resp.json())


def publish_template(t: Template) -> None:
    """Write the template and wait until passplan-administrator has published this version,
    then a moment for passplan-executive to take it."""
    with kafka.Tap(names.TEMPLATE_TOPIC) as tap:
        content.write_template(t.contact_type, t.body())
        rec = tap.first(
            lambda r: (
                r.key == t.contact_type
                and r.type == names.TEMPLATE_UPDATE
                and r.data.get("version") == t.version
            ),
            PUBLISHED_WITHIN_S,
        )
    assert rec is not None, (
        f"template {t.contact_type} v{t.version} not published within {PUBLISHED_WITHIN_S:.0f} s"
    )
    time.sleep(SETTLE_REAL_S)


def new_type(label: str) -> str:
    return content.new_id(f"ex-{label}")


# ---- events ----


def at(rec: kafka.Record) -> datetime:
    """The event's simulated time (envelope `time`, design.md §2.1)."""
    return simtime.parse(str((rec.value or {}).get("time")))


def off_by(rec: kafka.Record, expected: datetime) -> float:
    return (at(rec) - expected).total_seconds()


def near(rec: kafka.Record | None, expected: datetime, what: str, tol: float = TOL_S) -> list[str]:
    if rec is None:
        return [f"{what}: not published"]
    d = off_by(rec, expected)
    if abs(d) > tol:
        return [f"{what} at {simtime.fmt(at(rec))}: {d:+.1f} s from {simtime.fmt(expected)}"]
    return []


class Seen:
    """passplan-executive's events about one spacecraft, from a tap on `TOPICS` (and any
    others), in the order they were published (one SCID, one partition per topic)."""

    def __init__(self, tap: kafka.Tap, scid: str, unique: bool = False) -> None:
        self.tap = tap
        self.scid = scid
        self.unique = unique  # count a redelivered event (same topic and id) once (TC-48)

    def of(self, *types: str, **data: Any) -> list[kafka.Record]:
        recs = self.tap.records(
            lambda r: (
                r.key == self.scid
                and r.type in types
                and all(r.data.get(k) == v for k, v in data.items())
            )
        )
        recs.sort(key=lambda r: (r.topic, r.partition, r.offset))
        return first_copies(recs) if self.unique else recs

    def wait(self, type_: str, timeout_s: float, count: int = 1, **data: Any) -> list[kafka.Record]:
        deadline = time.monotonic() + timeout_s
        while True:
            found = self.of(type_, **data)
            if len(found) >= count or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def one(self, type_: str, **data: Any) -> kafka.Record | None:
        found = self.of(type_, **data)
        return found[0] if len(found) == 1 else None

    def executes(self, ce_id: str | None = None) -> list[kafka.Record]:
        if ce_id is None:
            return self.of(names.TASK_EXECUTE)
        return self.of(names.TASK_EXECUTE, contact_execution_id=ce_id)

    def execute_of(self, ce_id: str, activity_id: str) -> list[kafka.Record]:
        return self.of(names.TASK_EXECUTE, contact_execution_id=ce_id, activity_id=activity_id)

    def completes_of(self, task_id: str) -> list[kafka.Record]:
        return self.of(names.TASK_COMPLETE, task_id=task_id)

    def cancels_of(self, execution_id: str) -> list[kafka.Record]:
        return self.of(names.TASK_CANCEL, execution_id=execution_id)

    def alerts(self, code: str | None = None) -> list[kafka.Record]:
        recs = self.of(names.ALERT_RAISE)
        return [r for r in recs if code is None or r.data.get("code") == code]


def first_copies(recs: list[kafka.Record]) -> list[kafka.Record]:
    """Each event once: the first record of every (topic, CloudEvent id)."""
    seen: set[tuple[str, str]] = set()
    out = []
    for r in recs:
        ident = (r.topic, str((r.value or {}).get("id")))
        if ident not in seen:
            seen.add(ident)
            out.append(r)
    return out


def refs(rec: kafka.Record) -> dict[str, Any]:
    r = rec.data.get("refs")
    return r if isinstance(r, dict) else {}


def outcomes(complete: kafka.Record) -> dict[str, dict[str, Any]]:
    """`contact.complete`'s activities[activity_id, result, reason] by activity ID."""
    out: dict[str, dict[str, Any]] = {}
    for a in complete.data.get("activities") or []:
        if isinstance(a, dict):
            out[str(a.get("activity_id"))] = a
    return out


@dataclass
class TaskRun:
    """One task as its events show it: the `task.execute`, the `task.cancel`s for its
    execution and its `task.complete`s."""

    execute: kafka.Record
    cancels: list[kafka.Record]
    completes: list[kafka.Record]

    @property
    def complete(self) -> kafka.Record | None:
        return self.completes[0] if self.completes else None

    @property
    def result(self) -> str | None:
        return None if self.complete is None else self.complete.data.get("result")

    @property
    def reason(self) -> str:
        return str((self.complete.data.get("reason") if self.complete else "") or "")


def task_run(seen: Seen, ce_id: str, activity_id: str) -> tuple[TaskRun | None, list[str]]:
    """The one task of a contact's activity, or the problems if there isn't exactly one."""
    exes = seen.execute_of(ce_id, activity_id)
    if len(exes) != 1:
        return None, [f"{activity_id}: {len(exes)} task.execute, expected one"]
    exe = exes[0]
    run = TaskRun(
        exe,
        seen.cancels_of(str(exe.data.get("execution_id"))),
        seen.completes_of(str(exe.data.get("task_id"))),
    )
    problems = []
    if len(run.completes) != 1:
        problems.append(f"{activity_id}: {len(run.completes)} task.complete, expected one")
    return run, problems


def contains(text: Any, *parts: str) -> bool:
    low = str(text or "").lower()
    return all(p.lower() in low for p in parts)


# ---- a stand-in spacecraft's contacts ----


def start_at(c: rf.Contact) -> datetime:
    return c.aos + START_OFFSET


def stop_at(c: rf.Contact) -> datetime:
    return c.los + STOP_OFFSET


def run_until(target: datetime, slowest: float = 10.0) -> None:
    """Wait, at the current speed, until simulated time reaches `target`."""
    left = max((target - simtime.now()).total_seconds(), 0.0)
    simtime.wait_until(target, simtime.real_s(left, slowest))


def contact_events(seen: Seen, contact_id: str) -> dict[str, list[kafka.Record]]:
    return {
        t: seen.of(t, contact_id=contact_id)
        for t in (
            names.CONTACT_REJECT,
            names.CONTACT_START,
            names.CONTACT_STOP,
            names.CONTACT_COMPLETE,
        )
    }


def lifecycle_problems(seen: Seen, c: rf.Contact) -> tuple[str | None, list[str]]:
    """contact.start at AOS - 2 min and contact.stop at LOS + 2 min, once each, then one
    contact.complete (REQ-036, REQ-047). Returns the contact_execution_id and the problems."""
    ev = contact_events(seen, c.contact_id)
    p: list[str] = []
    for t in (names.CONTACT_START, names.CONTACT_STOP, names.CONTACT_COMPLETE):
        if len(ev[t]) != 1:
            p.append(f"{c.contact_id}: {len(ev[t])} {t}, expected one")
    if ev[names.CONTACT_REJECT]:
        p.append(f"{c.contact_id}: rejected")
    start = ev[names.CONTACT_START][0] if ev[names.CONTACT_START] else None
    stop = ev[names.CONTACT_STOP][0] if ev[names.CONTACT_STOP] else None
    done = ev[names.CONTACT_COMPLETE][0] if ev[names.CONTACT_COMPLETE] else None
    p += near(start, start_at(c), f"{c.contact_id} contact.start")
    p += near(stop, stop_at(c), f"{c.contact_id} contact.stop")
    ce_id = None if start is None else start.data.get("contact_execution_id")
    for rec in (stop, done):
        if rec is not None and ce_id is not None and rec.data.get("contact_execution_id") != ce_id:
            p.append(f"{c.contact_id}: {rec.type} names another contact_execution_id")
    if (
        stop is not None
        and done is not None
        and (done.partition, done.offset)
        < (
            stop.partition,
            stop.offset,
        )
    ):
        p.append(f"{c.contact_id}: contact.complete before contact.stop")
    for rec in (start, stop, done):
        if rec is not None:
            p += kafka.envelope_problems(
                rec, type_=str(rec.type), source=APP, key=c.scid, subject=c.scid
            )
    return (str(ce_id) if ce_id else None), p


def grade_problems(seen: Seen, c: rf.Contact, result: str, activities: dict[str, str]) -> list[str]:
    """contact.complete with `result` and exactly these template activities and results
    (BD-71: every template activity, including those that never started)."""
    done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
    if len(done) != 1:
        return [f"{c.contact_id}: {len(done)} contact.complete"]
    d = done[0].data
    p: list[str] = []
    if d.get("result") != result:
        p.append(f"{c.contact_id}: graded {d.get('result')!r}, expected {result!r}")
    got = {k: v.get("result") for k, v in outcomes(done[0]).items()}
    if got != activities:
        p.append(f"{c.contact_id}: contact.complete activities {got}, expected {activities}")
    return p


def state_report(scid: str, values: dict[str, Any], sampled_at: datetime) -> dict[str, Any]:
    """`command-control.spacecraft-state.report.v1` as command-control publishes it (§6.3),
    for a SCID of the tests' own. [stand-in]"""
    vals = {**rf.INITIAL, "tx_state": "on", **values}
    data = {
        "scid": scid,
        "sampled_at": simtime.fmt(sampled_at),
        "tx_state": vals["tx_state"],
        "battery_soc": vals["battery_soc"],
        "storage_used_pct": vals["storage_used_pct"],
        "schedule_version": vals["schedule_version"],
        "values": vals,
    }
    return kafka.cloudevent(
        names.STATE_REPORT, names.COMMAND_CONTROL, data, simtime.fmt(sampled_at), subject=scid
    )


def add_template(
    written: list[str],
    label: str,
    acts: list[Act],
    window: tuple[tuple[str, float], tuple[str, float]] = (("aos", 60), ("los", -60)),
) -> Template:
    """Write a template of the test's own and wait for it (fixture `ex_templates` removes
    it)."""
    t = Template(new_type(label), acts, window)
    written.append(t.contact_type)
    publish_template(t)
    return t


def add_dynamic(
    scid: str,
    procedure_id: str,
    arguments: dict[str, Any],
    cleanup: list[tuple[str, str]],
    position: int | None = None,
) -> str:
    """Put an activity on a spacecraft's dynamic list through passplan-administrator's API
    (design.md §5.3), as an operator; returns its activity ID."""
    resp = admin.add(scid, procedure_id, arguments, position=position, reason="acceptance test")
    assert resp.status_code == 201, f"add {procedure_id} to {scid}: HTTP {resp.status_code}"
    activity_id = str(resp.json()["activity_id"])
    cleanup.append((scid, activity_id))
    return activity_id


def wait_listed(scid: str, activity_ids: list[str], timeout_s: float = 10.0) -> None:
    """Until passplan-administrator's list holds these activities in this order, then a
    moment for passplan-executive to take the `dynamic-list.update`."""
    deadline = time.monotonic() + timeout_s
    while True:
        got = [a for a in admin.ids(admin.get_list(scid)) if a in activity_ids]
        if got == activity_ids:
            break
        if time.monotonic() > deadline:
            raise AssertionError(f"{scid}'s list holds {got}, expected {activity_ids}")
        time.sleep(0.2)
    time.sleep(SETTLE_REAL_S)


def listed(scid: str) -> list[str]:
    return [str(a) for a in admin.ids(admin.get_list(scid))]


LEAD_S = 150.0  # a stand-in contact's AOS this far ahead: contact.start 30 s (simulated) on


def soon(
    s: rf.StandIn, t: Template, length_s: float, lead_s: float = LEAD_S, **kw: Any
) -> rf.Contact:
    """A contact of template `t` for stand-in `s`, AOS `lead_s` ahead, `length_s` long."""
    aos = simtime.now() + timedelta(seconds=lead_s)
    return s.contact(aos, aos + timedelta(seconds=length_s), contact_type=t.contact_type, **kw)


def run_past(*cs: rf.Contact) -> None:
    """Run (at the current speed) until 10 s after the last contact.stop, then a moment for
    the last events to arrive."""
    run_until(max(stop_at(c) for c in cs) + timedelta(seconds=10))
    time.sleep(SETTLE_REAL_S)


def concurrent(seen: Seen, ce_ids: set[str] | None = None) -> list[str]:
    """Problems if two tasks of one contact execution ran at once (REQ-032): each task.execute
    must come after the task.complete of the one before it, by Kafka order on the task
    topic (one SCID, one partition)."""
    p: list[str] = []
    recs = seen.of(names.TASK_EXECUTE, names.TASK_COMPLETE)
    running: dict[str, str] = {}  # contact_execution_id -> task_id
    ce_of: dict[str, str] = {}
    for r in recs:
        ce = str(r.data.get("contact_execution_id") or ce_of.get(str(r.data.get("task_id")), ""))
        if ce_ids is not None and ce not in ce_ids:
            continue
        tid = str(r.data.get("task_id"))
        if r.type == names.TASK_EXECUTE:
            ce_of[tid] = ce
            if ce in running and running[ce] != tid:
                p.append(f"{r.data.get('activity_id')} started while task {running[ce]} ran")
            running[ce] = tid
        elif running.get(ce) == tid:
            del running[ce]
    return p
