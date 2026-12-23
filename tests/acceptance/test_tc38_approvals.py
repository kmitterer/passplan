"""TC-38 (REQ-023, REQ-024): a hazardous activity is approved, denied, and left unanswered.
Approval requested at least 15 min before `contact.start`. It runs only if approved.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py) with three
activities of a hazardous procedure of the tests' own (spacecraft, 10 s): `h-grant` at
AOS + 10 s, `h-deny` at AOS + 30 s, `h-none` at AOS + 50 s. The contact (300 s) is published
with its AOS 22 min ahead, so it is built more than 15 min before `contact.start`. The clock
runs at 10x throughout (D-34).

- one `passplan.approval.request` per activity on `passplan.contact.v1` (scid,
  contact_execution_id, contact_id, approval_id, activity_id, procedure_id, deadline), at
  `contact.start` - 15 min (within 2 s simulated), so at least 15 min before it; deadline =
  the activity's earliest start (design.md §4.5);
- the Ops Lead grants `h-grant` and denies `h-deny` (200 each);
- `h-grant` runs at its time and passes;
- `h-deny` never gets a `task.execute`; `contact.complete` lists it cancelled,
  `approval-denied`;
- `h-none` never gets a `task.execute`; cancelled, `approval-missing`, and an
  `approval-missing` alert is raised.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime
from support import operator as op

pytestmark = [
    pytest.mark.tc("TC-38"),
    pytest.mark.req("REQ-023", "REQ-024"),
    pytest.mark.slow,
]  # slow (#49): 22 min simulated before the contact, about 3.5 min real at 10x

AHEAD = timedelta(minutes=22)
LEAD = timedelta(minutes=15)
FIELDS = ("contact_execution_id", "approval_id", "procedure_id", "deadline")


def test_tc38_hazardous_activities_run_only_when_approved(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    simtime.set_speed(10)
    t = ex.add_template(
        ex_templates,
        "tc38",
        [
            ex.Act("h-grant", ex_procs["haz"], "aos", 10, {"sleep_s": 2}),
            ex.Act("h-deny", ex_procs["haz"], "aos", 30, {"sleep_s": 2}),
            ex.Act("h-none", ex_procs["haz"], "aos", 50, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc38")
    standins.append(s)
    aos = simtime.now() + AHEAD
    c = s.contact(aos, aos + timedelta(seconds=300), contact_type=t.contact_type)
    request_at = ex.start_at(c) - LEAD
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        time.sleep(ex.SETTLE_REAL_S)
        if seen.of(names.APPROVAL_REQUEST):
            problems.append("approval requested earlier than 15 min before contact.start")
        simtime.advance_to(request_at - timedelta(seconds=20), then_speed=10)
        reqs = seen.wait(names.APPROVAL_REQUEST, simtime.real_s(30, 10), count=3)
        by_act = {r.data.get("activity_id"): r for r in reqs}
        if len(reqs) != 3 or set(by_act) != {"h-grant", "h-deny", "h-none"}:
            problems.append(f"approval.requests for {[r.data.get('activity_id') for r in reqs]}")
        for aid, r in by_act.items():
            problems += kafka.envelope_problems(
                r, type_=names.APPROVAL_REQUEST, source=ex.APP, key=s.scid, subject=s.scid
            )
            if r.topic != names.CONTACT_TOPIC:
                problems.append(f"{aid}: approval.request on {r.topic}")
            problems += ex.near(r, request_at, f"{aid}: approval.request (contact.start - 15 min)")
            for f in FIELDS:
                if not r.data.get(f):
                    problems.append(f"{aid}: approval.request without {f}")
            if r.data.get("contact_id") != c.contact_id:
                problems.append(f"{aid}: approval.request for {r.data.get('contact_id')!r}")
            deadline = r.data.get("deadline")
            if deadline and simtime.parse(str(deadline)) != t.act(str(aid)).at(c):
                problems.append(f"{aid}: deadline {deadline}, expected its earliest start")
        if "h-grant" in by_act:
            problems += op.ok_problems(
                op.grant(str(by_act["h-grant"].data["approval_id"])), "grant"
            )
        if "h-deny" in by_act:
            problems += op.ok_problems(op.deny(str(by_act["h-deny"].data["approval_id"])), "deny")
        simtime.advance_to(ex.start_at(c) - timedelta(seconds=20), then_speed=10)
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        assert ce_id, "\n".join(problems)
        run, p = ex.task_run(seen, ce_id, "h-grant")
        problems += p
        if run is not None:
            problems += ex.near(run.execute, t.act("h-grant").at(c), "h-grant started")
            if run.result != "pass":
                problems.append(f"h-grant completed {run.result!r}")
        for aid in ("h-deny", "h-none"):
            if seen.execute_of(ce_id, aid):
                problems.append(f"{aid}: task.execute published")
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done:
            out = ex.outcomes(done[0])
            for aid, why in (("h-deny", "approval-denied"), ("h-none", "approval-missing")):
                a = out.get(aid, {})
                if a.get("result") != "cancelled" or not ex.contains(a.get("reason"), why):
                    problems.append(f"{aid}: {a}, expected cancelled, {why!r}")
        if not seen.alerts("approval-missing"):
            problems.append("no approval-missing alert")
    assert not problems, "\n".join(problems)
