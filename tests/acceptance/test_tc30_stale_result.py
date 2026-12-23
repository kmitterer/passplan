"""TC-30 (REQ-031): a result arrives for an execution that has been replaced by a retry. It
is ignored; the current execution isn't affected.

**Stand-in:** the prompt scenario of support/prompting.py, with `ask` taking 20 s
(simulated) before its step, so the retry's execution runs long enough to be interfered
with. Once the retry's `task.begin` has arrived, the test publishes, as command-control
would (`command-control.task.v1`, key SCID, source command-control), a `task.advance` and a
`task.finish` with result fail for the **old** execution (BD-56: passplan-executive ignores
any status event whose execution ID isn't the task's current one).

- no `task.complete` for `ask` before the retry's own `task.finish`; then exactly one,
  pass, with `executions` 2;
- no `task.stall` for the retry's execution; `next` runs after `ask` and passes.
"""

from __future__ import annotations

import time

import pytest

from support import executive as ex
from support import faults, kafka, names, prompting, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.tc("TC-30"), pytest.mark.req("REQ-031")]

ASK_SLEEP_S = 20


def _stale(type_: str, scid: str, task_id: str, execution_id: str, **extra) -> dict:
    data = {"scid": scid, "task_id": task_id, "execution_id": execution_id, **extra}
    return kafka.cloudevent(type_, names.COMMAND_CONTROL, data, simtime.now_text(), subject=scid)


def test_tc30_result_of_a_replaced_execution_is_ignored(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
) -> None:
    sc = prompting.scenario(
        "tc30", ex_procs, ex_templates, standins, fault_injector, ask_sleep_s=ASK_SLEEP_S
    )
    scid = sc.s.scid
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, scid)
        sc.s.publish([sc.c])
        notice = sc.prompt(seen)
        task_id = str(notice.data.get("task_id"))
        old_id = str(notice.data.get("execution_id"))
        problems += op.ok_problems(op.respond(str(notice.data.get("prompt_id")), "retry"), "retry")
        begins = [
            r
            for r in seen.wait(
                names.TASK_BEGIN, prompting.DONE_WITHIN_REAL_S, count=2, task_id=task_id
            )
            if r.data.get("execution_id") != old_id
        ]
        assert begins, "the retry's execution never began"
        new_id = str(begins[0].data.get("execution_id"))
        kafka.publish(
            names.CC_TASK_TOPIC,
            scid,
            _stale(names.TASK_ADVANCE, scid, task_id, old_id, step=1, step_count=1),
        )
        kafka.publish(
            names.CC_TASK_TOPIC,
            scid,
            _stale(
                names.TASK_FINISH,
                scid,
                task_id,
                old_id,
                step=0,
                result="fail",
                failed_step=1,
                message="stale result of a replaced execution (acceptance test)",
            ),
        )
        time.sleep(ex.SETTLE_REAL_S)
        own_finish = prompting.finish_of(seen, new_id)
        early = seen.completes_of(task_id)
        if early and own_finish is None:
            problems.append(f"ask completed on the stale result: {early[0].data}")
        done = prompting.wait_complete(seen, task_id)
        ex.run_past(sc.c)
        ce_id, p = ex.lifecycle_problems(seen, sc.c)
        problems += p
        completes = seen.completes_of(task_id)
        if len(completes) != 1:
            problems.append(f"{len(completes)} task.complete for ask, expected one")
        if done is None or done.data.get("result") != "pass":
            problems.append(f"ask completed {None if done is None else done.data}")
        elif prompting.executions_count(done) != 2:
            problems.append(f"ask: executions {done.data.get('executions')!r}, expected 2")
        if seen.of(names.TASK_STALL, execution_id=new_id):
            problems.append("the retry's execution stalled")
        if ce_id:
            nxt, p = ex.task_run(seen, ce_id, "next")
            problems += p
            if nxt is not None and nxt.result != "pass":
                problems.append(f"next completed {nxt.result!r}")
    assert not problems, "\n".join(problems)
