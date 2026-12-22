"""TC-37 (REQ-040, REQ-041): a spacecraft is paused during a task and resumed before LOS. The
task finishes and is recorded; late activities then start if they fit. Other spacecraft
aren't affected.

**Stand-in:** two spacecraft of the tests' own, A and B, one template of the tests' own
(support/executive.py) and one contact each at the same time (SVB-1, FBK-1), 300 s:
`run` (spacecraft, 20 s) at AOS and `late` (spacecraft, 10 s) at AOS + 10 s.

The Ops Lead pauses A at AOS + 5 s (while `run` runs) and resumes it at AOS + 100 s.

- A: `run` carries on and completes pass (recorded: one `task.complete`); no `task.execute`
  between its completion and the resume; `late` starts at the resume (within 2 s
  simulated) and passes; A is graded pass;
- B: `late` starts when its `run` completes (not held back by A's pause); B graded pass.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.tc("TC-37"), pytest.mark.req("REQ-040", "REQ-041")]


def test_tc37_pause_during_a_task_then_resume(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc37",
        [
            ex.Act("run", ex_procs["sc20"], "aos", 0, {"sleep_s": 20}),
            ex.Act("late", ex_procs["sc"], "aos", 10, {"sleep_s": 2}),
        ],
    )
    a, b = rf.StandIn("tc37a"), rf.StandIn("tc37b")
    standins += [a, b]
    ca = ex.soon(a, t, 300, antenna="SVB-1")
    cb = b.contact(ca.aos, ca.los, "FBK-1", t.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        sa, sb = ex.Seen(tap, a.scid), ex.Seen(tap, b.scid)
        a.publish([ca])
        b.publish([cb])
        ex.run_until(ca.aos + timedelta(seconds=5))
        problems += op.ok_problems(op.pause([a.scid]), "pause A")
        selections.paused.add(a.scid)
        ex.run_until(ca.aos + timedelta(seconds=100))
        resumed = simtime.now()
        problems += op.ok_problems(op.unpause([a.scid]), "resume A")
        selections.paused.discard(a.scid)
        ex.run_past(ca, cb)
        ce_a, p = ex.lifecycle_problems(sa, ca)
        problems += p
        ce_b, p = ex.lifecycle_problems(sb, cb)
        problems += p
        assert ce_a, "\n".join(problems)
        assert ce_b, "\n".join(problems)
        run, p = ex.task_run(sa, ce_a, "run")
        problems += p
        if run is not None:
            if run.result != "pass" or run.cancels:
                problems.append(f"A run: {run.result!r}, {len(run.cancels)} task.cancel")
            if run.complete is not None:
                paused_starts = [
                    r.data.get("activity_id")
                    for r in sa.executes(ce_a)
                    if ex.at(run.complete) <= ex.at(r) < resumed
                ]
                if paused_starts:
                    problems.append(f"A: {paused_starts} started while paused")
        late, p = ex.task_run(sa, ce_a, "late")
        problems += p
        if late is not None:
            problems += ex.near(late.execute, resumed, "A late started at the resume")
        problems += ex.grade_problems(sa, ca, "pass", {"run": "pass", "late": "pass"})
        brun, p = ex.task_run(sb, ce_b, "run")
        problems += p
        blate, p = ex.task_run(sb, ce_b, "late")
        problems += p
        if brun is not None and blate is not None and brun.complete is not None:
            problems += ex.near(blate.execute, ex.at(brun.complete), "B late after B run")
        problems += ex.grade_problems(sb, cb, "pass", {"run": "pass", "late": "pass"})
    assert not problems, "\n".join(problems)
