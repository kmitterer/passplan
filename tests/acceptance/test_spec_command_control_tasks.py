"""Supporting checks (not test cases) of command-control's task executions, design.md §6.3
(model: `TaskExecutionStates`), driven directly with `passplan.task.execute.v1` and
`passplan.task.cancel.v1`. The tests stand in for passplan-executive, which has no domain
behaviour in increment 3 (support/cc.py), and use their own procedures (support/procs.py).

- begin, advance per verified step, finish pass; begin within 2 s (real) of execute; step
  timing in simulated time at 1x and 10x (D-34); several executions of one spacecraft at
  once;
- every row of "How an execution ends": run returns early, more steps than `STEPS`, an
  uncaught `StepFailed`, any other exception, cancel while requested, running and
  prompting, cancel after finish, cancel for an unknown execution then a late execute; and
  the three failures before `task.begin` (`procedure unknown`, `script unavailable`,
  `script invalid`);
- prompts with and without `failed_step`, then cancel; a step that fails and is caught
  (`recover`);
- a duplicate `task.execute` in any state (REQ-030); events that don't validate;
- `GET /v1/executions/{id}` while running, prompting and complete, and 404;
- the 2 s (real) unwind limit on a cancel;
- (destructive) passplan-administrator down: `script unavailable`, and a cancel while
  requested; a restart of command-control: `interrupted by restart`, and a `task.execute`
  published while it was down is still run.

Ground commands (`GEP_CHECK`, `ARCHIVE_TELEMETRY`) need no link, so these tests run on any
scenario spacecraft at any time. Unless a test says otherwise the clock runs at 10x
(test-cases.md §1).
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import pytest

from support import cc, compose, config, kafka, logs, names, procs, rf, simtime
from support import http as web

pytestmark = [pytest.mark.spec("design §6.3")]

QUIET_REAL_S = 2.0  # real: how long to watch for events that must not come
FINISH_SIM_S = 60.0  # simulated: a bound on waiting for a short script to finish
TOL = cc.TOL_SIM_S
CANCEL_WITHIN_REAL_S = cc.UNWIND_REAL_S + cc.MESSAGE_ALLOWANCE_REAL_S
STILL_READY_REAL_S = 15.0  # real: command-control is expected to stay ready
CAUGHT = "caught step 2: condition not met within 2 s"  # `recover`, numbers as {:g} (§6.6)


@pytest.fixture
def speed10(restore_clock: tuple[float, bool]) -> None:
    """10x (test-cases.md §1); `restore_clock` puts the speed back afterwards."""
    simtime.set_speed(10)


@pytest.fixture(scope="module")
def scid(stack_ready: None) -> str:
    """A scenario spacecraft. Ground commands don't use the RF path, so any will do; one
    without a contact soon keeps the other scripts' uplinks (none here) off the air."""
    return rf.quiet_scid(600)


def _run(t: kafka.Tap, exe: cc.Execution, finish_sim_s: float = FINISH_SIM_S) -> list[kafka.Record]:
    """Execute, wait for the finish, then watch a little longer for anything after it."""
    cc.execute(exe)
    fin = cc.wait_finish(t, exe, simtime.real_s(finish_sim_s))
    assert fin is not None, (
        f"{exe.procedure_id}: no task.finish within {finish_sim_s:.0f} s (simulated)"
    )
    time.sleep(QUIET_REAL_S)
    return cc.events(t, exe)


def _record(exe: cc.Execution) -> Any:
    resp = cc.get_execution(exe.execution_id)
    assert resp.status_code == 200, f"GET /v1/executions/{{id}}: HTTP {resp.status_code}"
    return resp.json()


def _timing(problems: list[str], what: str, got: float, expected: float) -> None:
    if abs(got - expected) > TOL:
        problems.append(f"{what}: {got:.2f} s (simulated), expected {expected:.0f} ± {TOL:.0f} s")


# ---- begin, advance, finish ----


@pytest.mark.req("REQ-030", "REQ-031", "REQ-702")
@pytest.mark.parametrize("speed", config.speeds_within([1, 10, 30]))
def test_spec_pass_with_begin_advance_finish_at_speed(
    speed: float, scid: str, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """`pass-ground` (GEP_CHECK; `gep_ready == true`) and `archive` (ARCHIVE_TELEMETRY;
    `archive_done == true`) run at once for one spacecraft. Each: `task.begin` within 2 s
    (real) of the execute with `step_count` 2, `task.advance` 1 and 2, `task.finish` pass,
    `completed 2 steps`, step 2. Ground commands are verified at once and set their value
    5 s and 10 s (simulated) later; nothing is uplinked."""
    simtime.set_speed(speed)
    gep = cc.Execution(scid, cc_procs["pass-ground"], kind="template", activity_id="gep-check")
    arc = cc.Execution(scid, cc_procs["archive"], kind="template", activity_id="archive")
    problems: list[str] = []
    with cc.tap() as t:
        cc.execute(gep)
        cc.execute(arc)
        for exe in (gep, arc):
            begin = cc.wait_type(t, exe, names.TASK_BEGIN, 10)
            if begin is None:
                problems.append(f"{exe.procedure_id}: no task.begin within 10 s (real)")
            elif begin.received_mono - exe.published_mono > cc.BEGIN_WITHIN_REAL_S:
                problems.append(
                    f"{exe.procedure_id}: task.begin {begin.received_mono - exe.published_mono:.2f}"
                    f" s (real) after task.execute, more than {cc.BEGIN_WITHIN_REAL_S:.0f} s"
                )
        for exe in (gep, arc):
            assert cc.wait_finish(t, exe, simtime.real_s(30, speed)), f"{exe.procedure_id}"
        time.sleep(QUIET_REAL_S)
        for exe, delay in ((gep, 5.0), (arc, 10.0)):
            recs = cc.events(t, exe)
            problems += cc.lifecycle_problems(
                recs,
                exe,
                result="pass",
                message="completed 2 steps",
                step=2,
                step_count=2,
                advances=[1, 2],
            )
            if len(recs) == 4:
                begin, adv1, adv2, fin = recs
                _timing(problems, f"{exe.procedure_id} begin to step 1", cc.gap_s(begin, adv1), 0)
                _timing(problems, f"{exe.procedure_id} step 1 to 2", cc.gap_s(adv1, adv2), delay)
                _timing(problems, f"{exe.procedure_id} step 2 to finish", cc.gap_s(adv2, fin), 0)
            if cc.uplinks(t, exe):
                problems.append(f"{exe.procedure_id}: a ground command was uplinked")
            problems += cc.record_problems(
                _record(exe),
                exe,
                state="complete",
                result="pass",
                step=2,
                step_count=2,
                message="completed 2 steps",
            )
    assert not problems, "\n".join(problems)


# ---- how an execution ends ----

ENDINGS: dict[str, dict[str, Any]] = {
    "ends-early": dict(
        result="fail", message="ended after step 1 of 3", step=1, step_count=3, advances=[1]
    ),
    "no-steps": dict(
        result="fail", message="ended after step 0 of 1", step=0, step_count=1, advances=[]
    ),
    "ends-after-caught": dict(
        result="fail", message="ended after step 2 of 3", step=1, step_count=3, advances=[1]
    ),
    "too-many": dict(
        result="fail", message="more steps than STEPS", step=1, step_count=1, advances=[1]
    ),
    "uncaught-fail": dict(
        result="fail",
        message=cc.not_met(3),
        step=1,
        failed_step=2,
        step_count=3,
        advances=[1],
    ),
    "raises": dict(
        result="fail", message="script error: ZzTestBoom", step=1, step_count=2, advances=[1]
    ),
    "raises-base": dict(
        result="fail",
        message="script error: ZzTestBaseBoom",
        step=1,
        step_count=2,
        advances=[1],
    ),
    "bad-condition": dict(
        result="fail",
        message="invalid condition",
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    ),
    "recover": dict(
        result="pass", message="completed 3 steps", step=3, step_count=3, advances=[1, 3]
    ),
}


@pytest.mark.req("REQ-031")
@pytest.mark.parametrize("case", sorted(ENDINGS))
def test_spec_how_an_execution_ends(
    case: str, scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """One row of §6.3 "How an execution ends" per case (support/procs.py says what each
    script does): result, message, step, failed_step, and the steps advanced. The record
    agrees with the finish."""
    exe = cc.Execution(scid, cc_procs[case])
    expected = ENDINGS[case]
    with cc.tap() as t:
        recs = _run(t, exe)
    problems = cc.lifecycle_problems(recs, exe, **expected)
    body = _record(exe)
    problems += cc.record_problems(
        body,
        exe,
        state="complete",
        result=expected["result"],
        step=expected["step"],
        step_count=expected["step_count"],
        failed_step=expected.get("failed_step", cc.ABSENT),
        message=expected["message"],
    )
    texts = cc.log_texts(body) if isinstance(body, dict) else []
    if case == "too-many" and any("step 2 was allowed to run" in x for x in texts):
        problems.append("the script carried on after a step past STEPS started")
    if case == "recover" and CAUGHT not in texts:
        problems.append(f"StepFailed.step/.message not as expected; log: {texts}")
    if case == "uncaught-fail" and len(recs) >= 2:
        adv1 = next((r for r in recs if r.type == names.TASK_ADVANCE), None)
        if adv1 is not None:
            _timing(problems, "step 2 timeout", cc.gap_s(adv1, recs[-1]), 3)
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
@pytest.mark.parametrize("case", procs.INVALID)
def test_spec_invalid_script_fails_before_begin(
    case: str, scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A script without an integer `STEPS` >= 1 and `async def run(ctx, args)` (or one that
    doesn't compile) finishes as fail, `script invalid`, step 0, with no `task.begin` and no
    `failed_step`."""
    exe = cc.Execution(scid, cc_procs[case])
    with cc.tap() as t:
        recs = _run(t, exe)
    problems = cc.lifecycle_problems(
        recs, exe, result="fail", message="script invalid", step=0, step_count=None, advances=[]
    )
    problems += cc.record_problems(
        _record(exe), exe, state="complete", result="fail", message="script invalid"
    )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
def test_spec_unknown_procedure_fails_before_begin(scid: str, speed10: None) -> None:
    """A procedure passplan-administrator doesn't know (404) finishes as fail, `procedure
    unknown`, step 0, with no `task.begin` and no `failed_step`."""
    exe = cc.Execution(scid, f"zz-test-unknown-{uuid.uuid4().hex[:8]}")
    with cc.tap() as t:
        recs = _run(t, exe)
    problems = cc.lifecycle_problems(
        recs, exe, result="fail", message="procedure unknown", step=0, step_count=None
    )
    assert not problems, "\n".join(problems)


# ---- prompts ----

PROMPTS = {
    # case: (failed_step in the prompt, step after the cancel, steps advanced, STEPS)
    "prompt-on-fail": (2, 1, [1], 2),
    "prompt-plain": (None, 0, [], 1),
    "prompt-after-recovery": (None, 3, [1, 3], 3),
}


@pytest.mark.req("REQ-031", "REQ-032")
@pytest.mark.parametrize("case", sorted(PROMPTS))
def test_spec_prompt_then_cancel(
    case: str, scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """`ctx.prompt` publishes `task.prompt` (`failed_step` only if the latest step failed)
    and the execution waits in `prompting`: it never returns. The record shows the prompt.
    `task.cancel` then finishes it as cancelled, `cancelled: <reason>`, with the last
    verified step, within 2 s (real) plus message time."""
    failed_step, step, advances, step_count = PROMPTS[case]
    exe = cc.Execution(scid, cc_procs[case])
    reason = f"zz-test prompt answered {uuid.uuid4().hex[:6]}"
    problems: list[str] = []
    with cc.tap() as t:
        cc.execute(exe)
        prompt = cc.wait_type(t, exe, names.TASK_PROMPT, simtime.real_s(30))
        assert prompt is not None, f"{case}: no task.prompt"
        if failed_step is None and "failed_step" in prompt.data:
            problems.append(f"prompt carries failed_step {prompt.data['failed_step']}")
        if failed_step is not None and prompt.data.get("failed_step") != failed_step:
            problems.append(f"prompt failed_step {prompt.data.get('failed_step')!r}")
        time.sleep(simtime.sim_to_real(5))  # 5 s simulated: it must still be prompting
        problems += cc.record_problems(
            _record(exe),
            exe,
            state="prompting",
            step=step,
            step_count=step_count,
            prompt_id=prompt.data.get("prompt_id"),
        )
        if cc.wait_finish(t, exe, 0):
            problems.append("finished while prompting, without a cancel")
        sent = cc.cancel(exe, reason)
        fin = cc.wait_finish(t, exe, 10)
        assert fin is not None, "no task.finish after task.cancel"
        if fin.received_mono - sent > CANCEL_WITHIN_REAL_S:
            problems.append(f"cancel confirmed {fin.received_mono - sent:.2f} s (real) later")
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
    problems += cc.lifecycle_problems(
        recs,
        exe,
        result="cancelled",
        message=f"cancelled: {reason}",
        step=step,
        step_count=step_count,
        advances=advances,
        prompts=1,
    )
    problems += cc.record_problems(
        _record(exe), exe, state="complete", result="cancelled", message=f"cancelled: {reason}"
    )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
def test_spec_prompt_text_is_at_most_500_characters(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A prompt text over 500 characters is cut to 500 (§6.6), in `task.prompt` and in the
    record."""
    asked = "zz" + "".join(f"{i:04d}" for i in range(150))  # 602 characters
    exe = cc.Execution(scid, cc_procs["prompt-plain"], arguments={"text": asked})
    with cc.tap() as t:
        cc.execute(exe)
        prompt = cc.wait_type(t, exe, names.TASK_PROMPT, simtime.real_s(30))
        shown = (_record(exe).get("prompt") or {}).get("text") if prompt else None
        cc.cancel(exe)
        cc.wait_finish(t, exe, 10)
    assert prompt is not None, "no task.prompt"
    want = asked[: cc.PROMPT_TEXT_MAX]
    text = prompt.data.get("text")
    assert text == want, f"task.prompt text of {len(str(text))} characters, not the first 500"
    assert shown == want, f"record prompt.text of {len(str(shown))} characters, not the first 500"


# ---- cancels ----


@pytest.mark.req("REQ-032")
def test_spec_cancel_while_running(scid: str, cc_procs: procs.Procedures, speed10: None) -> None:
    """A running execution (sleeping in its script) is cancelled: `cancelled: <reason>`,
    step 0, no advance, within 2 s (real) plus message time. While it runs, the record
    says `running` with `step_count` from `task.begin` and no result."""
    exe = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 3600})
    reason = "zz-test bound reached"
    problems: list[str] = []
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_type(t, exe, names.TASK_BEGIN, 10), "no task.begin"
        problems += cc.record_problems(_record(exe), exe, state="running", step_count=2)
        sent = cc.cancel(exe, reason)
        fin = cc.wait_finish(t, exe, 10)
        assert fin is not None, "no task.finish after task.cancel"
        if fin.received_mono - sent > CANCEL_WITHIN_REAL_S:
            problems.append(f"cancel confirmed {fin.received_mono - sent:.2f} s (real) later")
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
    problems += cc.lifecycle_problems(
        recs,
        exe,
        result="cancelled",
        message=f"cancelled: {reason}",
        step=0,
        step_count=2,
        advances=[],
    )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-032")
def test_spec_cancel_of_a_script_that_does_not_unwind(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A script that keeps sleeping when cancelled (`stubborn`): command-control waits at
    most 2 s (real) for it to unwind, then confirms the cancel; nothing follows the finish."""
    exe = cc.Execution(scid, cc_procs["stubborn"])
    reason = "zz-test stubborn"
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_type(t, exe, names.TASK_BEGIN, 10), "no task.begin"
        sent = cc.cancel(exe, reason)
        fin = cc.wait_finish(t, exe, 15)
        assert fin is not None, "no task.finish within 15 s (real) of task.cancel"
        late = fin.received_mono - sent
        time.sleep(QUIET_REAL_S + 2)
        recs = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="cancelled",
        message=f"cancelled: {reason}",
        step=0,
        step_count=1,
        advances=[],
    )
    if late > CANCEL_WITHIN_REAL_S:
        problems.append(
            f"cancel confirmed {late:.2f} s (real) after task.cancel; command-control waits "
            f"at most {cc.UNWIND_REAL_S:.0f} s for the script"
        )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-032")
def test_spec_cancel_right_after_execute(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """`task.execute` and `task.cancel` back to back (one partition, in order): the cancel
    finds the execution requested (fetching its script) or just running; either way it
    finishes once, cancelled, with no advance."""
    exe = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 3600})
    reason = "zz-test early cancel"
    with cc.tap() as t:
        exe.published_sim = simtime.now()
        exe.event = exe.execute_event()
        cc.send_in_order([exe.event, exe.cancel_event(reason)])
        exe.published_mono = time.monotonic()
        assert cc.wait_finish(t, exe, 15), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
    begun = any(r.type == names.TASK_BEGIN for r in recs)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="cancelled",
        message=f"cancelled: {reason}",
        step=0,
        step_count=2 if begun else None,
        advances=[],
    )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-032")
def test_spec_cancel_after_finish_changes_nothing(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A cancel after `task.finish` publishes nothing and is logged at info with
    `cancel-after-finish`; the pass published first stands (TC-17)."""
    exe = cc.Execution(scid, cc_procs["pass-ground"])
    with cc.tap() as t:
        before = _run(t, exe)
        cc.cancel(exe, "zz-test too late")
        time.sleep(QUIET_REAL_S + 1)
        after = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        after, exe, result="pass", message="completed 2 steps", step=2, step_count=2
    )
    if len(after) != len(before):
        problems.append(f"events after the late cancel: {[r.type for r in after[len(before) :]]}")
    problems += cc.record_problems(_record(exe), exe, state="complete", result="pass")
    lines = logs.with_code(
        logs.entries(names.COMMAND_CONTROL), "cancel-after-finish", execution_id=exe.execution_id
    )
    if not any(x.get("log.level") == "info" for x in lines):
        problems.append("no info log line with cancel-after-finish for the execution")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-030", "REQ-032")
def test_spec_cancel_before_execute_then_late_execute(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A cancel for an unknown execution finishes it as cancelled, `cancelled before
    execute`, step 0, with no begin; the ID is recorded, so the `task.execute` that comes
    later is ignored (logged at info with `execution-duplicate`) and nothing runs. Its record
    (§6.6): complete, cancelled, with the scid and task_id of the cancel and no procedure_id
    or arguments."""
    exe = cc.Execution(scid, cc_procs["pass-ground"])
    with cc.tap() as t:
        exe.event = exe.execute_event()
        cc.cancel(exe, "zz-test before execute")
        assert cc.wait_finish(t, exe, 10), "no task.finish for a cancel of an unknown execution"
        kafka.publish(names.TASK_TOPIC, exe.scid, exe.event)
        time.sleep(QUIET_REAL_S + simtime.sim_to_real(10))  # pass-ground would take ~5 s
        recs = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="cancelled",
        message="cancelled before execute",
        step=0,
        step_count=None,
        advances=[],
    )
    resp = cc.get_execution(exe.execution_id)
    if resp.status_code != 200:
        problems.append(f"GET /v1/executions/{{id}}: HTTP {resp.status_code}, expected 200")
    else:
        body = resp.json()
        want = {"state": "complete", "result": "cancelled", "scid": scid, "task_id": exe.task_id}
        for k, v in want.items():
            if body.get(k) != v:
                problems.append(f"record {k} {body.get(k)!r}, expected {v!r}")
        problems += [f"record has {k}" for k in ("procedure_id", "arguments") if k in body]
    lines = logs.with_code(
        logs.entries(names.COMMAND_CONTROL), "execution-duplicate", execution_id=exe.execution_id
    )
    if not any(x.get("log.level") == "info" for x in lines):
        problems.append("no info log line with execution-duplicate for the late execute")
    assert not problems, "\n".join(problems)


# ---- duplicates and invalid events ----


@pytest.mark.req("REQ-030")
def test_spec_duplicate_execute_is_ignored_in_any_state(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A `task.execute` whose `execution_id` command-control knows is ignored and logged at
    info with `execution-duplicate`: sent again while running (the same event, and one
    naming another procedure), and again after the finish. One begin, one finish."""
    exe = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 10})
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_type(t, exe, names.TASK_BEGIN, 10), "no task.begin"
        assert exe.event is not None
        kafka.publish(names.TASK_TOPIC, scid, exe.event)  # the very same event again
        other = dict(exe.event, id=str(uuid.uuid4()))
        other["data"] = dict(exe.event["data"], procedure_id=cc_procs["no-steps"])
        kafka.publish(names.TASK_TOPIC, scid, other)
        assert cc.wait_finish(t, exe, simtime.real_s(40)), "no task.finish"
        kafka.publish(names.TASK_TOPIC, scid, dict(exe.event, id=str(uuid.uuid4())))
        time.sleep(QUIET_REAL_S + simtime.sim_to_real(20))
        recs = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        recs, exe, result="pass", message="completed 2 steps", step=2, step_count=2, advances=[1, 2]
    )
    lines = logs.with_code(
        logs.entries(names.COMMAND_CONTROL), "execution-duplicate", execution_id=exe.execution_id
    )
    n_info = sum(1 for x in lines if x.get("log.level") == "info")
    if n_info < 3:
        problems.append(f"{n_info} info log lines with execution-duplicate, expected 3")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-030")
def test_spec_invalid_task_events_are_skipped(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A `task.execute` whose payload doesn't validate (no `procedure_id`; an `execution_id`
    that is not an ID) is logged at warn with `event-rejected` (logging.md §3.1: "an event's
    payload doesn't validate") and skipped; a message that isn't a CloudEvent at all is
    logged at warn with `event-ignored` and skipped (§6.6). Nothing is published for them,
    and a valid `task.execute` with the same `execution_id` then runs."""
    exe = cc.Execution(scid, cc_procs["pass-ground"])
    bad_id = cc.Execution(scid, cc_procs["pass-ground"], execution_id="zz test/not an id!")
    no_proc = exe.execute_event()
    del no_proc["data"]["procedure_id"]
    ignored_before = len(_ignored_lines())
    with cc.tap() as t:
        kafka.publish(names.TASK_TOPIC, scid, no_proc)
        bad_event = bad_id.execute_event()
        kafka.publish(names.TASK_TOPIC, scid, bad_event)
        kafka.publish_raw(names.TASK_TOPIC, scid, b"zz-test: not an event")
        time.sleep(QUIET_REAL_S)
        early = cc.events(t, exe) + cc.events(t, bad_id)
        recs = _run(t, exe)
    problems = [f"published for an invalid event: {r.type}" for r in early]
    problems += cc.lifecycle_problems(
        recs, exe, result="pass", message="completed 2 steps", step=2, step_count=2, advances=[1, 2]
    )
    ids = {no_proc["id"], bad_event["id"]}
    rejected = [
        x
        for x in logs.with_code(logs.entries(names.COMMAND_CONTROL), "event-rejected")
        if x.get("log.level") == "warn" and x.get("labels.cloudevent_id") in ids
    ]
    if len(rejected) != 2:
        problems.append(f"{len(rejected)} warn log lines with event-rejected, expected 2")
    ignored = len(_ignored_lines()) - ignored_before
    if ignored != 1:
        problems.append(f"{ignored} new warn log lines with event-ignored, expected 1 (§6.6)")
    assert not problems, "\n".join(problems)


def _ignored_lines() -> list[dict[str, Any]]:
    """command-control's warn lines for a message on `passplan.task.v1` that isn't a
    CloudEvent (design.md §6.6, #13)."""
    return [
        x
        for x in logs.with_code(
            logs.entries(names.COMMAND_CONTROL), "event-ignored", topic=names.TASK_TOPIC
        )
        if x.get("log.level") == "warn"
    ]


# ---- the execution record ----


@pytest.mark.req("REQ-031")
def test_spec_execution_record_unknown_is_404(stack_ready: None) -> None:
    resp = cc.get_execution(str(uuid.uuid4()))
    assert resp.status_code == 404, f"HTTP {resp.status_code}, expected 404"
    assert resp.headers.get("content-type", "").startswith("application/problem+json"), (
        "404 is not problem+json (design.md §2.3)"
    )


FINISH_THEN_READ_RUNS = 20


@pytest.mark.req("REQ-031")
def test_spec_record_is_complete_once_task_finish_is_seen(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """§6.3 API (#10): once `task.finish` can be seen, `GET /v1/executions/{id}` shows the
    execution complete with the finish's result and message, never an earlier state. Read
    at once on seeing the finish, for 20 executions in a row."""
    problems: list[str] = []
    with cc.tap() as t:
        for _ in range(FINISH_THEN_READ_RUNS):
            exe = cc.Execution(scid, cc_procs["pass-ground"])
            cc.execute(exe)
            fin = cc.wait_finish(t, exe, simtime.real_s(FINISH_SIM_S))
            assert fin is not None, "no task.finish"
            body = _record(exe)
            got = {k: body.get(k) for k in ("state", "result", "message")}
            want = {
                "state": "complete",
                "result": fin.data.get("result"),
                "message": fin.data.get("message"),
            }
            if got != want:
                problems.append(f"{exe.execution_id[:8]}…: record {got} right after {want}")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-030", "REQ-031")
def test_spec_ctx_ids_arguments_and_log(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """`ctx.scid`, `ctx.task_id`, `ctx.execution_id` are the execution's; `args` are the
    task.execute's `arguments` unchanged (types included); `ctx.log` entries appear in the
    record, never on stdout (argument values stay out of the logs, TC-56)."""
    marker = f"zz-marker-{uuid.uuid4().hex}"
    arguments = {"text": "x y", "count": 3, "ratio": 2.5, "flag": True, "marker": marker}
    exe = cc.Execution(scid, cc_procs["ctx-echo"], arguments=arguments)
    with cc.tap() as t:
        recs = _run(t, exe)
    problems = cc.lifecycle_problems(
        recs, exe, result="pass", message="completed 1 steps", step=1, step_count=1, advances=[1]
    )
    body = _record(exe)
    texts = cc.log_texts(body)
    if f"ids {scid} {exe.task_id} {exe.execution_id}" not in texts:
        problems.append(f"ctx IDs not logged as expected: {texts}")
    if "args " + json.dumps(arguments, sort_keys=True) not in texts:
        problems.append(f"args differ from the arguments sent: {texts}")
    if body.get("arguments") != arguments or any(
        type(body.get("arguments", {}).get(k)) is not type(v) for k, v in arguments.items()
    ):
        problems.append(f"record arguments {body.get('arguments')!r}")
    if any(marker in line for line in compose.logs(names.COMMAND_CONTROL)):
        problems.append("a ctx.log text (an argument value) reached command-control's stdout")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
def test_spec_execution_log_is_bounded(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """60 log texts of 309 characters: the record keeps the first 50 (§6.6), each cut to
    200, as `{time, text}` entries."""
    exe = cc.Execution(scid, cc_procs["log-flood"])
    with cc.tap() as t:
        _run(t, exe)
    body = _record(exe)
    problems = cc.log_entry_problems(body)
    texts = cc.log_texts(body)
    want = [(f"entry {i:02d} " + "x" * 300)[: cc.LOG_TEXT_MAX] for i in range(cc.LOG_ENTRIES_MAX)]
    if texts != want:
        problems.append(
            f"{len(texts)} log entries of {sorted({len(x) for x in texts})} characters, "
            f"first {texts[0][:12] if texts else None!r}, "
            f"last {texts[-1][:12] if texts else None!r}"
            f"; expected entries 00 to 49 of 200 characters"
        )
    assert not problems, "\n".join(problems)


# ---- destructive: passplan-administrator down, command-control restarted ----


@pytest.mark.req("REQ-031", "REQ-032")
@pytest.mark.destructive
def test_spec_administrator_down_script_unavailable_and_cancel_while_requested(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """With passplan-administrator stopped, the script can't be fetched (2 s connect, 5 s
    total, at most 3 attempts): the execution finishes as fail, `script unavailable`, with
    no begin. A cancel sent while another is still fetching (requested) finishes it as
    cancelled, `cancelled: <reason>`, with no begin."""
    failing = cc.Execution(scid, cc_procs["pass-ground"])
    cancelled = cc.Execution(scid, cc_procs["pass-ground"])
    reason = "zz-test cancel while requested"
    with cc.tap() as t:
        try:
            compose.stop(names.ADMINISTRATOR)
            cc.execute(failing)
            cc.execute(cancelled)
            cc.cancel(cancelled, reason)
            # 3 attempts of at most 5 s each, plus backoff: well within 40 s (real).
            for exe in (failing, cancelled):
                assert cc.wait_finish(t, exe, 40), f"no task.finish ({exe.execution_id[:8]})"
            time.sleep(QUIET_REAL_S)
        finally:
            compose.start(names.ADMINISTRATOR)
            statuses = web.wait_until_ready([names.ADMINISTRATOR], timeout=config.RECOVERY_S)
        problems = cc.lifecycle_problems(
            cc.events(t, failing),
            failing,
            result="fail",
            message="script unavailable",
            step=0,
            step_count=None,
        )
        problems += cc.lifecycle_problems(
            cc.events(t, cancelled),
            cancelled,
            result="cancelled",
            message=f"cancelled: {reason}",
            step=0,
            step_count=None,
        )
    assert web.all_ready(statuses), f"passplan-administrator not ready again: {statuses}"
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031", "REQ-705")
@pytest.mark.destructive
def test_spec_restart_interrupts_executions_and_continues_the_topic(
    scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """command-control restarts with one execution running and one prompting: both finish
    as fail, `interrupted by restart`, with no `failed_step`. One that finished before
    publishes nothing again. A `task.execute` published while command-control was down is
    run once it is back (topics continue from the saved offsets, ADR 0008)."""
    done = cc.Execution(scid, cc_procs["pass-ground"])
    running = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 3600})
    prompting = cc.Execution(scid, cc_procs["prompt-plain"])
    while_down = cc.Execution(scid, cc_procs["pass-ground"])
    with cc.tap() as t:
        _run(t, done)
        cc.execute(running)
        cc.execute(prompting)
        assert cc.wait_type(t, running, names.TASK_BEGIN, 10), "no task.begin (running)"
        assert cc.wait_type(t, prompting, names.TASK_PROMPT, 10), "no task.prompt"
        n_done = len(cc.events(t, done))
        try:
            compose.stop(names.COMMAND_CONTROL)
            cc.execute(while_down)
        finally:
            compose.start(names.COMMAND_CONTROL)
        statuses = web.wait_until_ready([names.COMMAND_CONTROL], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"command-control not ready again: {statuses}"
        for exe in (running, prompting, while_down):
            assert cc.wait_finish(t, exe, 30), f"no task.finish ({exe.procedure_id})"
        time.sleep(QUIET_REAL_S)
        problems = cc.lifecycle_problems(
            cc.events(t, running),
            running,
            result="fail",
            message="interrupted by restart",
            step=0,
            step_count=2,
            advances=[],
        )
        problems += cc.lifecycle_problems(
            cc.events(t, prompting),
            prompting,
            result="fail",
            message="interrupted by restart",
            step=0,
            step_count=1,
            advances=[],
            prompts=1,
        )
        problems += cc.lifecycle_problems(
            cc.events(t, while_down),
            while_down,
            result="pass",
            message="completed 2 steps",
            step=2,
            step_count=2,
            advances=[1, 2],
        )
        if len(cc.events(t, done)) != n_done:
            problems.append("an execution finished before the restart published again")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
@pytest.mark.destructive
@pytest.mark.parametrize(
    ("case", "exception"),
    [("raises-exit", "SystemExit"), ("raises-interrupt", "KeyboardInterrupt")],
)
def test_spec_script_raising_system_exit_fails_only_its_execution(
    case: str, exception: str, scid: str, cc_procs: procs.Procedures, speed10: None
) -> None:
    """A script that raises `SystemExit` or `KeyboardInterrupt` is "any other exception"
    (§6.3, §6.6 #14): its execution finishes as fail, `script error: <class name>`, step 1.
    command-control carries on: the container isn't restarted and another execution,
    running at the time, is not interrupted (it is cancelled at the end). Destructive
    because, if command-control lets the exception through, the service stops."""
    exiting = cc.Execution(scid, cc_procs[case])
    other = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 3600})
    reason = f"zz-test cancel after {exception}"
    started_at = compose.inspect(compose.container_id(names.COMMAND_CONTROL))["State"]["StartedAt"]
    problems: list[str] = []
    with cc.tap() as t:
        try:
            cc.execute(other)
            assert cc.wait_type(t, other, names.TASK_BEGIN, 10), "no task.begin (other)"
            cc.execute(exiting)
            fin = cc.wait_finish(t, exiting, simtime.real_s(FINISH_SIM_S))
            if fin is None:
                problems.append(f"no task.finish within {FINISH_SIM_S:.0f} s (simulated)")
            time.sleep(QUIET_REAL_S)
            problems += cc.lifecycle_problems(
                cc.events(t, exiting),
                exiting,
                result="fail",
                message=f"script error: {exception}",
                step=1,
                step_count=2,
                advances=[1],
            )
            early = cc.wait_finish(t, other, 0.1)
            if early is not None:
                problems.append(f"the other execution finished: {early.data.get('message')!r}")
            else:
                cc.cancel(other, reason)
                if cc.wait_finish(t, other, CANCEL_WITHIN_REAL_S + 5) is None:
                    problems.append("the other execution didn't finish after its cancel")
        finally:
            statuses = web.wait_until_ready([names.COMMAND_CONTROL], timeout=STILL_READY_REAL_S)
            now_started = compose.inspect(compose.container_id(names.COMMAND_CONTROL))["State"]
            if not web.all_ready(statuses):
                # restore the stack: a stopped service in a running container stays so
                problems.append(f"command-control not ready afterwards: {statuses}")
                compose.stop(names.COMMAND_CONTROL)
                compose.start(names.COMMAND_CONTROL)
                restored = web.wait_until_ready([names.COMMAND_CONTROL], timeout=config.RECOVERY_S)
                assert web.all_ready(restored), f"command-control not ready again: {restored}"
    if now_started["StartedAt"] != started_at:
        problems.append(
            f"command-control restarted (started {started_at}, now {now_started['StartedAt']},"
            f" restart count {now_started.get('RestartCount')})"
        )
    assert not problems, "\n".join(problems)
