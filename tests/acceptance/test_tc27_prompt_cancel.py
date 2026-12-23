"""TC-27 (REQ-042): as TC-26, answered cancel. The task completes as cancelled and the next
activity starts.

**Stand-in:** the prompt scenario of support/prompting.py (`ask` prompts, `next` waits).

- `respond` `cancel` → 200 (design.md §4.9);
- one `task.cancel` for the prompting execution; `ask` completes cancelled only once
  command-control's `task.finish` for it has arrived (BD-57), and has no other
  `task.execute`;
- `next` starts when `ask` has completed or at its own earliest start (AOS + 5 s),
  whichever is later (within 2 s simulated), and passes.
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import faults, kafka, names, prompting, rf
from support import operator as op

pytestmark = [pytest.mark.tc("TC-27"), pytest.mark.req("REQ-042")]


def test_tc27_cancel_completes_the_task_and_moves_on(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
) -> None:
    sc = prompting.scenario("tc27", ex_procs, ex_templates, standins, fault_injector)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, sc.s.scid)
        sc.s.publish([sc.c])
        notice = sc.prompt(seen)
        task_id = str(notice.data.get("task_id"))
        exe_id = str(notice.data.get("execution_id"))
        r = op.respond(str(notice.data.get("prompt_id")), "cancel")
        problems += op.ok_problems(r, "respond cancel")
        done = prompting.wait_complete(seen, task_id)
        ex.run_past(sc.c)
        ce_id, p = ex.lifecycle_problems(seen, sc.c)
        problems += p
        assert ce_id, "\n".join(problems)
        if len(seen.cancels_of(exe_id)) != 1:
            problems.append(f"{len(seen.cancels_of(exe_id))} task.cancel, expected one")
        finish = prompting.finish_of(seen, exe_id)
        if done is None or done.data.get("result") != "cancelled":
            problems.append(f"ask completed {None if done is None else done.data}")
        elif finish is None:
            problems.append("ask completed, but command-control never finished the execution")
        elif not prompting.after(done, finish):
            problems.append("ask completed before its execution's task.finish")
        if len(prompting.executions(seen, ce_id, "ask")) != 1:
            problems.append("ask was started again")
        nxt, p = ex.task_run(seen, ce_id, "next")
        problems += p
        if nxt is not None and done is not None:
            due = max(ex.at(done), sc.t.act("next").at(sc.c))
            problems += ex.near(nxt.execute, due, "next (after ask, not before its time)")
            if nxt.result != "pass":
                problems.append(f"next completed {nxt.result!r}")
    assert not problems, "\n".join(problems)
