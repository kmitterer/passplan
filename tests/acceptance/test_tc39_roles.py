"""TC-39 (REQ-054): the Operator role tries to approve and to pause; then the Ops Lead does.
The Operator is refused (403) and nothing changes. The Ops Lead succeeds.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py) with one
hazardous activity `haz` (AOS + 60 s); the contact is built 150 s ahead, so the approval is
requested at once (design.md §4.5).

As the Operator (`X-Demo-Role: operator`):
- grant → 403 problem; pause → 403 problem;
- nothing changes: no `operator-action.record` for the spacecraft, `GET /v1/spacecraft`
  still shows `operating`, and the approval is still open (the Ops Lead's grant of the same
  approval is accepted).
As the Ops Lead (`X-Demo-Role: ops-lead`):
- grant → 200; pause → 200 (`paused`); resume → 200 (`operating`); one record each;
- `haz` runs at its time (its approval was granted, and the spacecraft runs again).
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf
from support import operator as op

pytestmark = [pytest.mark.tc("TC-39"), pytest.mark.req("REQ-054")]


def test_tc39_operator_role_cannot_approve_or_pause(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates, "tc39", [ex.Act("haz", ex_procs["haz"], "aos", 60, {"sleep_s": 2})]
    )
    s = rf.StandIn("tc39")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.OPERATOR_ACTION_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        reqs = seen.wait(names.APPROVAL_REQUEST, 10)
        assert reqs, "no approval.request for haz"
        approval_id = str(reqs[0].data.get("approval_id"))

        problems += op.forbidden_problems(
            op.grant(approval_id, headers=op.OPERATOR), "grant as Operator"
        )
        problems += op.forbidden_problems(
            op.pause([s.scid], headers=op.OPERATOR), "pause as Operator"
        )
        time.sleep(ex.SETTLE_REAL_S)
        if op.records(tap, s.scid):
            problems.append("a refused request was recorded")
        mode = (op.spacecraft(s.scid) or {}).get("passplan_mode")
        if mode != "operating":
            problems.append(f"after the Operator's pause: passplan_mode {mode!r}")

        problems += op.ok_problems(op.grant(approval_id), "grant as Ops Lead")
        problems += op.ok_problems(op.pause([s.scid]), "pause as Ops Lead")
        selections.paused.add(s.scid)
        got = op.wait_spacecraft(s.scid, "passplan_mode", "paused")
        if got != "paused":
            problems.append(f"after the Ops Lead's pause: passplan_mode {got!r}")
        problems += op.ok_problems(op.unpause([s.scid]), "resume as Ops Lead")
        selections.paused.discard(s.scid)
        got = op.wait_spacecraft(s.scid, "passplan_mode", "operating")
        if got != "operating":
            problems.append(f"after the Ops Lead's resume: passplan_mode {got!r}")
        for action in (op.A_GRANT, op.A_PAUSE, op.A_UNPAUSE):
            n = len(op.wait_records(tap, s.scid, action))
            if n != 1:
                problems.append(f"{n} {action} records, expected one")
        ex.run_until(t.act("haz").at(c) + timedelta(seconds=20))
        starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
        ce_id = str(starts[0].data.get("contact_execution_id")) if starts else ""
        run, p = ex.task_run(seen, ce_id, "haz")
        problems += p
        if run is not None:
            problems += ex.near(run.execute, t.act("haz").at(c), "haz started")
    assert not problems, "\n".join(problems)
