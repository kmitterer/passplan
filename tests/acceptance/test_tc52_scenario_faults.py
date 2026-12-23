"""TC-52 (REQ-704): each fault of design.md §6.7, injected on demand (`POST /v1/faults` on the
emulator) and from a scenario (`POST /v1/scenario/faults` on sim-clock, §6.8), has the same
effect.

The effects on passplan-executive are TC-22 to TC-32's own tests, which inject on demand
(fail-step: TC-18, TC-23, TC-24; prompt: TC-26 to TC-30; stall: TC-25, TC-28;
ignore-cancel: TC-22; no-link: TC-31; drop-early: TC-32). A fault does what it does
whichever way it arrives, so this test checks each kind's own effect at the emulator, twice:
once injected on demand and once through the scenario runner, on its own spacecraft or
contact each time. The scenario entry falls due 3 s (simulated) after it is added; the test
waits until `GET /v1/scenario/faults` shows it `posted` (with `posted_at` at or after `at`)
before it acts, and checks sim-clock's `fault-posted` log line for the target and kind.

**Stand-ins** (each says which):
- command-control: `task.execute` and `task.cancel` as passplan-executive (support/cc.py),
  for SCIDs of the tests' own, with the session's ground procedure (`sleep_s`, then
  `GEP_CHECK`, verified at once for any SCID; support/executive.py);
- ground: schedule snapshots for SCIDs of the tests' own (support/rf.py); contacts of 60 s,
  AOS 30 s ahead, of a type without a template, so passplan-executive runs nothing for them;
- spacecraft: a scenario spacecraft with no contact for the next minutes; `reject-command`
  is driven by publishing `ground.space-uplink.send.v1` NOOPs as ground would (stand-in for
  ground); `set-telemetry` is put back afterwards.

| kind | effect checked |
|---|---|
| fail-step step 1 | `task.finish` fail, failed_step 1, `injected failure at step 1` |
| prompt step 1 | `task.prompt` with the fault's text (then cancelled) |
| stall begin 20 s | `task.begin` at least 20 s (simulated) after the `task.execute` |
| overrun 30 s | `task.finish` at least 31 s after `task.begin` (the script takes 1 s) |
| ignore-cancel | despite the `task.cancel`, one `task.finish` pass at its natural end (D-22) |
| no-link | no `signal.acquire` for the contact |
| drop-early 20 s | `signal.lose` at LOS - 20 s |
| late-aos 15 s | `signal.acquire` at AOS + 15 s |
| reject-command NOOP | the first NOOP doesn't count (`command_count` unchanged), the next does |
| set-telemetry | the vehicle shows the value set |

At 10x about 3 minutes real.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from support import cc, content, faults, hardening, kafka, logs, names, rf, simtime
from support import executive as ex

pytestmark = [pytest.mark.tc("TC-52"), pytest.mark.req("REQ-704")]

DUE_IN_SIM_S = 3.0  # a scenario entry's `at`, this far ahead
POSTED_WAIT_REAL_S = 10.0  # a bound on waiting for the entry to be posted, not a tolerance
TOL = simtime.TOLERANCE_SIM_S
PATHS = ("on demand", "scenario")
STALL_S = 20
OVERRUN_S = 30
DROP_S = 20
LATE_S = 15
IGNORED_RUN_S = 40
REJECT_REASON = "zz-test-rejected"


@dataclass
class Ctx:
    injector: faults.Injector
    scenario: hardening.ScenarioFaults
    ex_procs: ex.ExecProcedures
    standins: list[rf.StandIn]
    restore: list[Callable[[], None]]

    def arm(self, path: str, target: str, body: dict[str, Any]) -> list[str]:
        """Inject the fault on demand, or through the scenario runner and wait until it is
        posted."""
        if path == "on demand":
            self.injector.inject(target, body)
            return []
        sent = self.scenario.add(simtime.now() + timedelta(seconds=DUE_IN_SIM_S), target, body)
        listed = self.scenario.wait_posted(sent, POSTED_WAIT_REAL_S)
        return hardening.entry_problems(listed, sent)


def _scid(label: str) -> str:
    return f"{content.TEST_PREFIX}tc52-{label}-{uuid.uuid4().hex[:6]}"


# ---- command-control ----


def _execution(ctx: Ctx, kind: str, sleep_s: float) -> cc.Execution:
    return cc.Execution(_scid(kind), ctx.ex_procs["gnd"], arguments={"sleep_s": sleep_s})


def _cc(kind: str, extra: dict[str, Any], sleep_s: float = 1.0) -> Callable[[Ctx, str], list]:
    def run(ctx: Ctx, path: str) -> list[str]:
        exe = _execution(ctx, kind, sleep_s)
        body = {"kind": kind, "scid": exe.scid, "procedure_id": exe.procedure_id, **extra}
        p = ctx.arm(path, faults.CC, body)
        with cc.tap() as t:
            cc.execute(exe)
            p += CC_CHECKS[kind](t, exe)
            if cc.wait_finish(t, exe, 0.1) is None:
                cc.cancel(exe, "zz-test done")  # end it whatever happened
        return p

    return run


def _fail_step(t: kafka.Tap, exe: cc.Execution) -> list[str]:
    fin = cc.wait_finish(t, exe, simtime.real_s(30))
    if fin is None:
        return ["fail-step: no task.finish"]
    d = fin.data
    p = []
    if d.get("result") != "fail" or d.get("failed_step") != 1:
        p.append(f"fail-step: finish {d.get('result')!r}, failed_step {d.get('failed_step')!r}")
    if d.get("message") != faults.INJECTED.format(k=1):
        p.append(f"fail-step: message {d.get('message')!r}")
    return p


def _prompt(t: kafka.Tap, exe: cc.Execution) -> list[str]:
    rec = cc.wait_type(t, exe, names.TASK_PROMPT, simtime.real_s(30))
    if rec is None:
        return ["prompt: no task.prompt"]
    if rec.data.get("text") != faults.PROMPT_TEXT:
        return [f"prompt: text {rec.data.get('text')!r}, expected the fault's"]
    return []


def _stall(t: kafka.Tap, exe: cc.Execution) -> list[str]:
    begin = cc.wait_type(t, exe, names.TASK_BEGIN, simtime.real_s(STALL_S + 30))
    if begin is None or exe.published_sim is None:
        return ["stall begin: no task.begin"]
    held = (cc.sim_time(begin) - exe.published_sim).total_seconds()
    if held < STALL_S - TOL:
        return [f"stall begin: task.begin {held:.1f} s after task.execute, expected {STALL_S} s"]
    return []


def _overrun(t: kafka.Tap, exe: cc.Execution) -> list[str]:
    fin = cc.wait_finish(t, exe, simtime.real_s(OVERRUN_S + 30))
    begin = cc.wait_type(t, exe, names.TASK_BEGIN, 1.0)
    if fin is None or begin is None:
        return ["overrun: no task.begin or task.finish"]
    took = cc.gap_s(begin, fin)
    if took < 1 + OVERRUN_S - TOL:
        return [f"overrun: finished {took:.1f} s after task.begin, expected {1 + OVERRUN_S} s"]
    if fin.data.get("result") != "pass":
        return [f"overrun: finished {fin.data.get('result')!r}, expected pass"]
    return []


def _ignore_cancel(t: kafka.Tap, exe: cc.Execution) -> list[str]:
    """D-22: the cancel is ignored; the procedure runs to its natural end and reports its
    real result (pass)."""
    begin = cc.wait_type(t, exe, names.TASK_BEGIN, cc.BEGIN_WITHIN_REAL_S + 2)
    if begin is None:
        return ["ignore-cancel: no task.begin"]
    cc.cancel(exe)
    fin = cc.wait_finish(t, exe, simtime.real_s(IGNORED_RUN_S + 30))
    if fin is None:
        return ["ignore-cancel: no task.finish after the script's natural end"]
    p: list[str] = []
    took = cc.gap_s(begin, fin)
    if took < IGNORED_RUN_S - TOL:
        p.append(f"ignore-cancel: finished {took:.1f} s after task.begin, before its natural end")
    if fin.data.get("result") != "pass":
        p.append(
            f"ignore-cancel: finished {fin.data.get('result')!r}, expected its real result pass"
        )
    finishes = t.records(cc.of(exe, names.TASK_FINISH))
    if len(finishes) != 1:
        p.append(f"ignore-cancel: {len(finishes)} task.finish, expected one")
    return p


CC_CHECKS: dict[str, Callable[[kafka.Tap, cc.Execution], list[str]]] = {
    "fail-step": _fail_step,
    "prompt": _prompt,
    "stall": _stall,
    "overrun": _overrun,
    "ignore-cancel": _ignore_cancel,
}


# ---- ground ----


def _ground(kind: str, extra: dict[str, Any]) -> Callable[[Ctx, str], list]:
    def run(ctx: Ctx, path: str) -> list[str]:
        s = rf.StandIn(f"tc52-{kind}")
        ctx.standins.append(s)
        aos = simtime.now() + timedelta(seconds=30)
        c = s.contact(aos, aos + timedelta(seconds=60), antenna="SVB-3")
        with kafka.Tap(names.CONTACT_STATUS_TOPIC) as tap:
            s.publish([c])
            body = {"kind": kind, "scid": c.scid, "contact_id": c.contact_id, **extra}
            p = ctx.arm(path, faults.GROUND, body)
            ex.run_until(c.los + timedelta(seconds=5))
            time.sleep(1.0)
            sig = [
                r
                for r in tap.records(lambda r: r.key == c.scid)
                if r.type in (names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE)
                and r.data.get("contact_id") == c.contact_id
            ]
            p += GROUND_CHECKS[kind](sig, c)
        return p

    return run


def _no_link(sig: list[kafka.Record], c: rf.Contact) -> list[str]:
    if any(r.type == names.SIGNAL_ACQUIRE for r in sig):
        return ["no-link: ground acquired the signal"]
    return []


def _one(sig: list[kafka.Record], type_: str, kind: str) -> tuple[kafka.Record | None, list]:
    recs = [r for r in sig if r.type == type_]
    if len(recs) != 1:
        return None, [f"{kind}: {len(recs)} {type_}, expected one"]
    return recs[0], []


def _drop_early(sig: list[kafka.Record], c: rf.Contact) -> list[str]:
    lose, p = _one(sig, names.SIGNAL_LOSE, "drop-early")
    return p + ex.near(lose, c.los - timedelta(seconds=DROP_S), "drop-early: signal.lose")


def _late_aos(sig: list[kafka.Record], c: rf.Contact) -> list[str]:
    acq, p = _one(sig, names.SIGNAL_ACQUIRE, "late-aos")
    return p + ex.near(acq, c.aos + timedelta(seconds=LATE_S), "late-aos: signal.acquire")


GROUND_CHECKS: dict[str, Callable[[list[kafka.Record], rf.Contact], list[str]]] = {
    "no-link": _no_link,
    "drop-early": _drop_early,
    "late-aos": _late_aos,
}


# ---- spacecraft ----


def _noop(scid: str) -> None:
    """`ground.space-uplink.send.v1` NOOP, as ground forwards it (stand-in for ground)."""
    data = {
        "scid": scid,
        "command_id": str(uuid.uuid4()),
        "command": "NOOP",
        "params": {},
        "execution_id": str(uuid.uuid4()),
    }
    event = kafka.cloudevent(
        names.SPACE_UPLINK_SEND, names.GROUND, data, simtime.now_text(), subject=scid
    )
    kafka.publish(names.SPACE_UPLINK_TOPIC, scid, event)


def _count(scid: str) -> int:
    return int(rf.vehicle(scid)["command_count"])


def _reject_command(ctx: Ctx, path: str) -> list[str]:
    scid = rf.quiet_scid(600)
    body = {"kind": "reject-command", "scid": scid, "command": "NOOP", "reason": REJECT_REASON}
    p = ctx.arm(path, faults.SPACECRAFT, body)
    before = _count(scid)
    _noop(scid)
    time.sleep(2.0)
    if (after := _count(scid)) != before:
        p.append(f"reject-command: command_count {before} -> {after} after a rejected NOOP")
    _noop(scid)
    time.sleep(2.0)
    if (again := _count(scid)) != after + 1:
        p.append(f"reject-command: the next NOOP took command_count {after} -> {again}")
    return p


def _set_telemetry(ctx: Ctx, path: str) -> list[str]:
    scid = rf.quiet_scid(600)
    original = rf.vehicle(scid)["temperature_c"]
    ctx.restore.append(lambda: rf.set_telemetry(scid, {"temperature_c": original}))
    wanted = 31.5 if path == "on demand" else 32.5
    body = {"kind": "set-telemetry", "scid": scid, "values": {"temperature_c": wanted}}
    p = ctx.arm(path, faults.SPACECRAFT, body)
    time.sleep(0.5)
    got = rf.vehicle(scid)["temperature_c"]
    if got != wanted:
        p.append(f"set-telemetry: temperature_c {got!r}, expected {wanted}")
    return p


# ---- the test ----

KINDS: dict[str, tuple[str, Callable[[Ctx, str], list[str]]]] = {
    "fail-step": (faults.CC, _cc("fail-step", {"step": 1})),
    "prompt": (faults.CC, _cc("prompt", {"step": 1, "text": faults.PROMPT_TEXT})),
    "stall": (faults.CC, _cc("stall", {"phase": "begin", "seconds": STALL_S})),
    "overrun": (faults.CC, _cc("overrun", {"seconds": OVERRUN_S})),
    "ignore-cancel": (faults.CC, _cc("ignore-cancel", {}, sleep_s=IGNORED_RUN_S)),
    "no-link": (faults.GROUND, _ground("no-link", {})),
    "drop-early": (faults.GROUND, _ground("drop-early", {"seconds_before_los": DROP_S})),
    "late-aos": (faults.GROUND, _ground("late-aos", {"seconds": LATE_S})),
    "reject-command": (faults.SPACECRAFT, _reject_command),
    "set-telemetry": (faults.SPACECRAFT, _set_telemetry),
}


@pytest.mark.parametrize("kind", list(KINDS))
def test_tc52_fault_has_the_same_effect_on_demand_and_from_the_scenario(
    kind: str,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
    scenario_faults: hardening.ScenarioFaults,
) -> None:
    target, run = KINDS[kind]
    ctx = Ctx(fault_injector, scenario_faults, ex_procs, standins, [])
    problems: list[str] = []
    try:
        for path in PATHS:
            problems += [f"{path}: {x}" for x in run(ctx, path)]
    finally:
        for undo in ctx.restore:
            undo()
    lines = logs.entries(hardening.SIM_CLOCK)
    for sent in ctx.scenario.added:
        if sent["target"] != target or sent["fault"].get("kind") != kind:
            continue
        if not hardening.fault_posted_lines(lines, target, kind, sent["index"]):
            problems.append(
                f"sim-clock logged no {hardening.FAULT_POSTED} for entry {sent['index']} "
                f"({target} {kind})"
            )
    assert not problems, f"{kind}:\n" + "\n".join(problems)


def test_tc52_a_scenario_fault_without_a_target_is_refused(stack_ready: None) -> None:
    """design.md §2.4: a request body with a missing field is refused with 422; nothing is
    added to the runner's list."""
    body = {"at": simtime.now_text(), "fault": {"kind": "clear"}}
    resp = hardening.post_scenario_fault(body)
    assert resp.status_code == 422, (
        f"POST {hardening.SCENARIO_FAULTS} without target: HTTP {resp.status_code}, expected 422"
    )
