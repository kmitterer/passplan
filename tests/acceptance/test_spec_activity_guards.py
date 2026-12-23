"""Issue #30: the pause, hold and manual-mode guards of the activity machines (behavior.sysml
`TemplateActivityStates`, `DynamicActivityStates`; design.md §4.3, §4.9, D-35, D-36).
Only the cases no TC test already covers:

| guard | covered by |
|---|---|
| `due` while paused / held | TC-36, TC-37 / TC-33 |
| `select` while manual / paused | TC-35 / TC-36 |
| `operatorStart` while held / manual | TC-34 / TC-35 |
| `operatorStart` of an unapproved hazardous dynamic activity | TC-64 |
| `operatorStart` while paused (template and dynamic) | here |
| `dueFailsChecks` while held and while paused: waits, cancelled after | here |
| `operatorStart` of an unapproved hazardous template activity | here |

**Stand-in:** spacecraft and templates of the tests' own (support/executive.py); state
reports from the test (`kafka.Ticker`) where a constraint must be false.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, prompting, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.spec("design §4.3")]

EXECUTE_WITHIN_REAL_S = 5.0  # a bound on waiting for a task.execute that must not come


def _activity(contact_id: str, activity_id: str) -> dict:
    body = ex.contact(contact_id) or {}
    for a in body.get("activities") or []:
        if isinstance(a, dict) and a.get("activity_id") == activity_id:
            return a
    return {}


@pytest.mark.req("REQ-040", "REQ-044")
def test_spec_operator_start_while_paused_is_409_paused(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    selections: op.Selections,
) -> None:
    """A paused spacecraft starts nothing new, an operator start included: 409 `paused` for
    a template activity and for a dynamic one inside its window; no `task.execute`; after the
    resume the dynamic one is selected and passes, then the template activity starts on
    request (the refusals changed nothing)."""
    t = ex.add_template(
        ex_templates,
        "guardp",
        [ex.Act("tmpl", ex_procs["sc"], "los", -30, {"sleep_s": 2})],
    )
    s = rf.StandIn("guardp")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(s.scid, [d1])
    c = ex.soon(s, t, 400)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC, names.OPERATOR_ACTION_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=5))
        starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
        assert starts, "no contact.start"
        ce_id = str(starts[0].data.get("contact_execution_id"))
        problems += op.ok_problems(op.pause([s.scid]), "pause")
        selections.paused.add(s.scid)
        ex.run_until(c.aos + timedelta(seconds=70))  # inside the dynamic window
        for act in ("tmpl", d1):
            r = op.start(c.contact_id, act)
            problems += op.refused_problems(r, op.PAUSED, f"start {act} while paused")
        time.sleep(EXECUTE_WITHIN_REAL_S)
        for act in ("tmpl", d1):
            if seen.execute_of(ce_id, act):
                problems.append(f"{act}: task.execute after a refused start")
        if op.records(tap, s.scid, op.A_START):
            problems.append("a refused start was recorded")
        problems += op.ok_problems(op.unpause([s.scid]), "resume")
        selections.paused.discard(s.scid)
        # Resumed inside the window, d1 is selected at once (one task at a time, REQ-032):
        # wait until it completes before the operator starts tmpl.
        d1_runs = seen.wait(
            names.TASK_EXECUTE, EXECUTE_WITHIN_REAL_S, contact_execution_id=ce_id, activity_id=d1
        )
        if len(d1_runs) != 1:
            problems.append(f"d1 after resume: {len(d1_runs)} task.execute, expected one")
        else:
            done = prompting.wait_complete(seen, str(d1_runs[0].data.get("task_id")))
            if done is None or done.data.get("result") != "pass":
                problems.append(f"d1 after resume: {None if done is None else done.data}")
        problems += op.ok_problems(op.start(c.contact_id, "tmpl"), "start tmpl after resume")
        seen.wait(
            names.TASK_EXECUTE,
            EXECUTE_WITHIN_REAL_S,
            contact_execution_id=ce_id,
            activity_id="tmpl",
        )
        if len(seen.execute_of(ce_id, "tmpl")) != 1:
            problems.append(
                f"tmpl after resume: {len(seen.execute_of(ce_id, 'tmpl'))} task.execute"
            )
        ex.run_past(c)
        _, p = ex.lifecycle_problems(seen, c)
        problems += p
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-021", "REQ-024", "REQ-040", "REQ-043")
@pytest.mark.parametrize("how", ["held", "paused"])
def test_spec_a_due_activity_failing_its_checks_waits_out_a_hold_or_pause(
    how: str,
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    selections: op.Selections,
) -> None:
    """`dueFailsChecks` is guarded like `due` (D-35): a template activity that comes due
    with a false constraint while the contact is held or the spacecraft paused isn't
    cancelled then (only an approval deadline cancels during a hold or pause, D-27); it stays
    planned and is cancelled, with the constraint's reason, once the hold or pause ends."""
    t = ex.add_template(
        ex_templates,
        f"guard{how[0]}",
        [ex.Act("con", ex_procs["con"], "aos", 20, {"sleep_s": 2})],
    )
    s = rf.StandIn(f"guard{how[0]}")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []

    def report() -> dict:
        return ex.state_report(s.scid, {"battery_soc": 5}, simtime.now())

    with (
        kafka.Ticker(names.STATE_TOPIC, s.scid, report),
        kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap,
    ):
        seen = ex.Seen(tap, s.scid)
        time.sleep(ex.SETTLE_REAL_S)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=5))
        if how == "held":
            problems += op.ok_problems(op.hold(c.contact_id), "hold")
        else:
            problems += op.ok_problems(op.pause([s.scid]), "pause")
            selections.paused.add(s.scid)
        ex.run_until(c.aos + timedelta(seconds=60))  # `con` was due at AOS + 20 s
        during = _activity(c.contact_id, "con")
        if not during:
            problems.append(f"GET /v1/contacts/{c.contact_id}: no activity con")
        elif during.get("result") == "cancelled" or during.get("state") in ("cancelled",):
            problems.append(f"con cancelled while {how}: {during}")
        if how == "held":
            problems += op.ok_problems(op.resume(c.contact_id), "resume the contact")
        else:
            problems += op.ok_problems(op.unpause([s.scid]), "resume the spacecraft")
            selections.paused.discard(s.scid)
        deadline = time.monotonic() + 5.0
        after = _activity(c.contact_id, "con")
        while after.get("result") != "cancelled" and time.monotonic() < deadline:
            time.sleep(0.2)
            after = _activity(c.contact_id, "con")
        if after.get("result") != "cancelled":
            problems.append(f"con after the {how} ended: {after}, expected cancelled")
        elif "battery_soc" not in str(after.get("reason")):
            problems.append(f"con: reason {after.get('reason')!r} doesn't name battery_soc")
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if ce_id and seen.execute_of(ce_id, "con"):
            problems.append("con: task.execute published")
        problems += ex.grade_problems(seen, c, "fail", {"con": "cancelled"})
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-023", "REQ-044")
def test_spec_operator_start_of_an_unapproved_hazardous_template_activity_is_409(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    """`operatorStart` needs the checks to pass, the approval among them (REQ-023, §4.4): an
    operator start of a hazardous template activity with no granted approval gets 409
    `approval-missing`, and no `task.execute` (TC-64 covers the dynamic case)."""
    t = ex.add_template(
        ex_templates,
        "guardh",
        [ex.Act("haz", ex_procs["haz"], "los", -30, {"sleep_s": 2})],
    )
    s = rf.StandIn("guardh")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=10))
        starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
        assert starts, "no contact.start"
        ce_id = str(starts[0].data.get("contact_execution_id"))
        r = op.start(c.contact_id, "haz")
        problems += op.refused_problems(r, op.APPROVAL_MISSING, "start haz, not approved")
        time.sleep(EXECUTE_WITHIN_REAL_S)
        if seen.execute_of(ce_id, "haz"):
            problems.append("haz: task.execute after a refused start")
    assert not problems, "\n".join(problems)
