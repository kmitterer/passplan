"""TC-17 (REQ-032): an execution reports pass just after `task.cancel` was sent. Task
completes as pass.

**Stand-in:** a spacecraft of the tests' own and a template of the tests' own
(support/executive.py): `gep-check` at AOS - 30 s and `last` at LOS - 30 s, a procedure
that would run an hour and doesn't unwind when cancelled (command-control then waits 2 s
real before it reports the cancel, design.md §6.3). At LOS passplan-executive sends
`task.cancel` (REQ-039). As soon as the test sees it, it publishes the execution's
`command-control.task.finish.v1` with result `pass` ("completed 1 steps"), as command-control
would for a run that ended just then [stand-in]: a real run can't be made to end in that
instant on purpose. command-control's own `cancelled` finish follows about 2 s (real) later.

- One `task.complete` for the task, result `pass` (BD-60); the later `cancelled` finish
  changes nothing.
- `contact.complete` lists `last` as pass, and the contact is graded pass (REQ-047).
"""

from __future__ import annotations

import time

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime

pytestmark = [pytest.mark.tc("TC-17"), pytest.mark.req("REQ-032")]

CC_UNWIND_REAL_S = 2.0  # design.md §6.3


def test_tc17_pass_reported_after_cancel_completes_the_task_as_pass(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc17",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("last", ex_procs["stubborn"], "los", -30),
        ],
    )
    s = rf.StandIn("tc17")
    standins.append(s)
    c = ex.soon(s, t, 240)
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        timeout = simtime.real_s((c.los - simtime.now()).total_seconds() + 30, 10)
        cancel = tap.first(lambda r: r.key == s.scid and r.type == names.TASK_CANCEL, timeout)
        assert cancel is not None, "no task.cancel at LOS"
        d = cancel.data
        finish = kafka.cloudevent(
            names.TASK_FINISH,
            names.COMMAND_CONTROL,
            {
                "scid": s.scid,
                "task_id": d.get("task_id"),
                "execution_id": d.get("execution_id"),
                "result": "pass",
                "step": 1,
                "message": "completed 1 steps",
            },
            simtime.now_text(),
            subject=s.scid,
        )
        kafka.publish(names.CC_TASK_TOPIC, s.scid, finish)
        sent = time.monotonic()
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        run, p = ex.task_run(seen, ce_id, "last")
        problems += p
        if run is not None:
            problems += ex.near(cancel, c.los, "task.cancel (LOS)")
            if run.execute.data.get("execution_id") != d.get("execution_id"):
                problems.append("the task.cancel is not for last's execution")
            if run.result != "pass":
                problems.append(f"last: completed {run.result!r} ({run.reason!r}), expected pass")
        theirs = [
            r
            for r in tap.records(lambda r: r.key == s.scid and r.type == names.TASK_FINISH)
            if r.data.get("execution_id") == d.get("execution_id")
            and (r.value or {}).get("id") != finish["id"]
        ]
        if not theirs:
            problems.append(
                "command-control published no cancelled finish of its own: the test can't "
                "show that a later finish changes nothing"
            )
        elif theirs[0].received_mono < sent:
            problems.append("command-control's own finish came before the stand-in pass")
        problems += ex.grade_problems(seen, c, "pass", {"gep-check": "pass", "last": "pass"})
    assert not problems, "\n".join(problems)
