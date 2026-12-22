"""TC-26 (REQ-042): a procedure prompts and the operator answers retry. The old execution is
cancelled. Only after its `task.finish` does a new one start, with a new execution ID.
Nothing else starts meanwhile.

**Stand-in:** the prompt scenario of support/prompting.py: `ask` prompts (a command-control
fault), `next` waits behind it; `ask`'s procedure takes 5 s (simulated) to unwind a cancel,
so the old execution's `task.finish` comes visibly after the `task.cancel`.

- `POST /v1/prompts/{prompt_id}/respond` `retry` → 200 (design.md §4.9);
- one `task.cancel` for the old execution, then command-control's `task.finish` for it;
- one more `task.execute` for `ask`: the same task ID, a new execution ID, published no
  earlier than the old execution's `task.finish` (BD-56);
- no `task.execute` of another activity between the `task.cancel` and the new one;
- `ask` completes pass (the retry doesn't prompt; the fault applies once), with
  `executions` 2 (a count, or a list of two); `next` then runs and passes.
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import faults, kafka, names, prompting, rf
from support import operator as op

pytestmark = [pytest.mark.tc("TC-26"), pytest.mark.req("REQ-042")]


def test_tc26_retry_starts_a_new_execution_after_the_old_one_finished(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
) -> None:
    sc = prompting.scenario("tc26", ex_procs, ex_templates, standins, fault_injector)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, sc.s.scid)
        sc.s.publish([sc.c])
        notice = sc.prompt(seen)
        task_id = str(notice.data.get("task_id"))
        old_id = str(notice.data.get("execution_id"))
        r = op.respond(str(notice.data.get("prompt_id")), "retry")
        problems += op.ok_problems(r, "respond retry")
        done = prompting.wait_complete(seen, task_id)
        ex.run_past(sc.c)
        ce_id, p = ex.lifecycle_problems(seen, sc.c)
        problems += p
        assert ce_id, "\n".join(problems)
        cancels = seen.cancels_of(old_id)
        if len(cancels) != 1:
            problems.append(f"{len(cancels)} task.cancel for the old execution, expected one")
        old_finish = prompting.finish_of(seen, old_id)
        if old_finish is None:
            problems.append("no task.finish for the old execution")
        exes = prompting.executions(seen, ce_id, "ask")
        if len(exes) != 2:
            problems.append(f"{len(exes)} task.execute for ask, expected 2")
        else:
            new = exes[1]
            if new.data.get("task_id") != task_id:
                problems.append(
                    f"retry has task_id {new.data.get('task_id')!r}, expected {task_id}"
                )
            if new.data.get("execution_id") in (None, old_id):
                problems.append("retry has no new execution_id")
            if old_finish is not None and not prompting.after(new, old_finish):
                problems.append(
                    f"retry's task.execute at {ex.at(new)}, before the old execution's "
                    f"task.finish at {ex.at(old_finish)}"
                )
            if cancels:
                between = [
                    r.data.get("activity_id")
                    for r in seen.executes(ce_id)
                    if r.data.get("activity_id") != "ask"
                    and ex.at(cancels[0]) <= ex.at(r) <= ex.at(new)
                ]
                if between:
                    problems.append(f"{between} started while the retry waited")
        if done is None or done.data.get("result") != "pass":
            problems.append(f"ask completed {None if done is None else done.data}")
        elif prompting.executions_count(done) != 2:
            problems.append(f"ask: executions {done.data.get('executions')!r}, expected 2")
        nxt, p = ex.task_run(seen, ce_id, "next")
        problems += p
        if nxt is not None and done is not None and ex.at(nxt.execute) < ex.at(done):
            problems.append("next started before ask completed")
        problems += ex.concurrent(seen, {ce_id})
    assert not problems, "\n".join(problems)
