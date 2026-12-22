"""TC-28 (REQ-042): a retry that can't finish in time; then one that runs out of time while
the old execution is being cancelled. First: refused with the reason, and the prompt stays
open. Second: the task completes as cancelled.

**Stand-in:** spacecraft and templates of the tests' own (support/executive.py),
command-control faults (design.md §6.7).

First (BD-85): `big` (spacecraft, declares 120 s; five steps 2 s apart) at AOS + 10 s in a
300 s contact (bound LOS); a `prompt` fault at step 1. At AOS + 200 s (100 s left, less than
120 s + 5 s) the operator answers retry:
- 409 `does-not-fit` (design.md §4.9), and no `task.cancel`, no new `task.execute`;
- the prompt stays open: it is still on the UI's `/` (id `prompt-{prompt_id}`), and a
  `cancel` answer is then accepted (200) and the task completes cancelled.

Second (BD-85: "the checks run again when the old execution has finished"): `ask`
(spacecraft, declares 20 s) at LOS - 50 s; a `prompt` fault at step 1 and a `stall` fault
(phase `finish`, 20 s) that holds back its `task.finish` after a cancel. At LOS - 35 s the
operator answers retry: it fits then (20 s + 5 s ≤ 35 s), so it is accepted (200) and
`task.cancel` is sent; the old execution's `task.finish` comes about 20 s later, when the
retry no longer fits, so:
- no second `task.execute` for `ask`; it completes cancelled, after that `task.finish`.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, names, prompting, rf, simtime, ui
from support import operator as op

pytestmark = [pytest.mark.tc("TC-28"), pytest.mark.req("REQ-042")]


def test_tc28_retry_that_cannot_finish_in_time_is_refused(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
) -> None:
    t = ex.add_template(
        ex_templates, "tc28a", [ex.Act("big", ex_procs["steps"], "aos", 10, {"sleep_s": 2})]
    )
    s = rf.StandIn("tc28a")
    standins.append(s)
    fault_injector.prompt(s.scid, ex_procs["steps"], 1, faults.PROMPT_TEXT)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        lead = (c.aos - simtime.now()).total_seconds()
        notice = op.wait_prompt(seen, "big", simtime.real_s(lead, 10) + 15)
        assert notice is not None, "big: no passplan.task.prompt"
        prompt_id = str(notice.data.get("prompt_id"))
        exe_id = str(notice.data.get("execution_id"))
        task_id = str(notice.data.get("task_id"))
        ex.run_until(c.aos + timedelta(seconds=200))
        r = op.respond(prompt_id, "retry")
        problems += op.refused_problems(r, op.DOES_NOT_FIT, "retry with 100 s left")
        ex.run_until(simtime.now() + timedelta(seconds=10))
        if seen.cancels_of(exe_id):
            problems.append("the refused retry sent task.cancel")
        doc = ui.page(ui.ACTIVE)
        if doc.by_id(ui.id_prompt(prompt_id)) is None:
            problems.append(f"after the refusal the prompt isn't open on the UI ({ui.ACTIVE})")
        r = op.respond(prompt_id, "cancel")
        problems += op.ok_problems(r, "cancel after the refused retry")
        done = prompting.wait_complete(seen, task_id)
        if done is None or done.data.get("result") != "cancelled":
            problems.append(f"big completed {None if done is None else done.data}")
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if ce_id and len(seen.execute_of(ce_id, "big")) != 1:
            problems.append("big was started again")
    assert not problems, "\n".join(problems)


def test_tc28_retry_that_runs_out_of_time_while_cancelling_completes_cancelled(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
) -> None:
    t = ex.add_template(
        ex_templates, "tc28b", [ex.Act("ask", ex_procs["sc20"], "los", -50, {"sleep_s": 1})]
    )
    s = rf.StandIn("tc28b")
    standins.append(s)
    fault_injector.prompt(s.scid, ex_procs["sc20"], 1, faults.PROMPT_TEXT)
    fault_injector.stall(s.scid, ex_procs["sc20"], "finish", 20)
    c = ex.soon(s, t, 240)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        lead = (c.los - simtime.now()).total_seconds()
        notice = op.wait_prompt(seen, "ask", simtime.real_s(lead, 10))
        assert notice is not None, "ask: no passplan.task.prompt"
        prompt_id = str(notice.data.get("prompt_id"))
        exe_id = str(notice.data.get("execution_id"))
        task_id = str(notice.data.get("task_id"))
        ex.run_until(c.los - timedelta(seconds=35))
        asked = simtime.now()
        r = op.respond(prompt_id, "retry")
        problems += op.ok_problems(r, f"retry at LOS - {(c.los - asked).total_seconds():.0f} s")
        done = prompting.wait_complete(seen, task_id)
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if len(seen.cancels_of(exe_id)) != 1:
            problems.append(f"{len(seen.cancels_of(exe_id))} task.cancel, expected one")
        finish = prompting.finish_of(seen, exe_id)
        if finish is None:
            problems.append("no task.finish for the old execution")
        if done is None or done.data.get("result") != "cancelled":
            problems.append(f"ask completed {None if done is None else done.data}")
        elif finish is not None and not prompting.after(done, finish):
            problems.append("ask completed before the old execution's task.finish")
        if ce_id and len(seen.execute_of(ce_id, "ask")) != 1:
            problems.append("a retry was started though it no longer fit")
    assert not problems, "\n".join(problems)
