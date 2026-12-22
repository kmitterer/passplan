"""TC-10 (REQ-005): a list contains an activity whose procedure doesn't exist. Marked invalid
and never started; the others run.

**Stand-in:** a spacecraft of the tests' own, a template of the tests' own
(support/executive.py) with `gep-check` at AOS - 30 s and `archive-telemetry` at LOS. Its
dynamic list: `d1` (added by an operator), `dx` naming a procedure that never existed, then
`d2` (an operator again). passplan-administrator refuses an operator's add of an unknown
procedure (design.md §5.3), so `dx` comes from Mission Planning's `activity.add`, published
by a stand-in [stand-in], which passplan-administrator lists as it comes.

- An `alert.raise` with code `activity-invalid` naming `dx` (`refs.activity_id`), once the
  list reaches passplan-executive (within 5 s) and before the contact.
- No `task.execute` for `dx`, ever; `d1` and `d2` run in list order, pass, and get one
  `activity.complete` each.
- Graded pass: an activity that never started doesn't count (REQ-047).
"""

from __future__ import annotations

import time

import pytest

from support import content, kafka, names, rf
from support import executive as ex
from support.standins import mp_add

pytestmark = [pytest.mark.tc("TC-10"), pytest.mark.req("REQ-005")]

ALERT_WITHIN_REAL_S = 5.0


def test_tc10_activity_with_unknown_procedure_is_invalid_and_others_run(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc10",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
        ],
    )
    s = rf.StandIn("tc10")
    standins.append(s)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup)
        dx = content.new_id("mp-invalid")
        list_cleanup.append((s.scid, dx))
        mp_add(s.scid, dx, content.new_id("no-such-procedure"), {})
        ex.wait_listed(s.scid, [d1, dx])
        d2 = ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup)
        ex.wait_listed(s.scid, [d1, dx, d2])
        deadline = time.monotonic() + ALERT_WITHIN_REAL_S
        alerts: list[kafka.Record] = []
        while not alerts and time.monotonic() < deadline:
            alerts = [
                a for a in seen.alerts("activity-invalid") if ex.refs(a).get("activity_id") == dx
            ]
            time.sleep(0.2)
        problems: list[str] = []
        if len(alerts) != 1:
            problems.append(
                f"{len(alerts)} activity-invalid alerts naming {dx} before the contact, "
                f"expected one (alerts: {[a.data for a in seen.alerts()]})"
            )
        c = ex.soon(s, t, 300)
        s.publish([c])
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        assert ce_id, "\n".join(problems)
        if seen.of(names.TASK_EXECUTE, activity_id=dx):
            problems.append(f"dx {dx}: task.execute published")
        runs = []
        for act in (d1, d2):
            run, p = ex.task_run(seen, ce_id, act)
            problems += p
            if run is not None:
                runs.append(run)
                if run.result != "pass":
                    problems.append(f"{act}: {run.result} ({run.reason})")
            if len(seen.of(names.ACTIVITY_COMPLETE, activity_id=act)) != 1:
                problems.append(f"{act}: not exactly one activity.complete")
        if len(runs) == 2 and (runs[0].execute.offset > runs[1].execute.offset):
            problems.append("d2 started before d1 (list order)")
        problems += ex.grade_problems(seen, c, "pass", {a.activity_id: "pass" for a in t.acts})
    assert not problems, "\n".join(problems)
