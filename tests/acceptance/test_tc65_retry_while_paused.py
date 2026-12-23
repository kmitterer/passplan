"""TC-65 (REQ-040, REQ-042): a retry while the spacecraft is paused. A paused spacecraft
starts no new execution, a retry included (design.md §4.3, D-36): a retry answer is refused
with 409 `paused`, and a retry accepted before the pause completes the task as cancelled
when the old execution finishes.

**Stand-in:** the prompt scenario of support/prompting.py: `ask` prompts (a command-control
`prompt` fault at step 1), `next` waits behind it; `ask`'s procedure takes 5 s (simulated)
to unwind a cancel. Each part has a spacecraft of its own.

First part: once `ask` prompts, the Ops Lead pauses the spacecraft (200), then the operator
answers retry:
- 409 `paused`; nothing changes: no `task.cancel` for the execution, no `prompt.respond`
  record, the execution still prompting, and the prompt still open on the UI's `/`;
- a `cancel` answer is then accepted (200), and `ask` completes cancelled after the old
  execution's `task.finish`, with no second `task.execute`.

Second part: a `stall` fault (phase `finish`, 20 s simulated) holds back the old
execution's `task.finish` after the cancel. The operator answers retry (200, the spacecraft
operating), and the Ops Lead pauses the spacecraft at once, well before that `task.finish`:
- one `task.cancel`, then the old execution's `task.finish` after the pause;
- `ask` completes `cancelled`, after that `task.finish`, with a reason naming the refused
  retry and the pause ("retry refused: … paused");
- no second `task.execute` for `ask`, before or after the spacecraft is resumed.

**Deviation from the TC's wording, reported:** TC-65 sets the `ignore-cancel` fault for the
second part. With it command-control "publishes no `task.finish` after `task.cancel`"
(design.md §6.7), and a prompting execution never reaches a natural end, so the old
execution would never finish and the case couldn't happen. The `stall` fault of phase
`finish` delays that `task.finish` instead, as TC-28 does.
"""

from __future__ import annotations

import time

import pytest

from support import cc, faults, kafka, names, prompting, rf, simtime, ui
from support import executive as ex
from support import operator as op

pytestmark = [pytest.mark.tc("TC-65"), pytest.mark.req("REQ-040", "REQ-042")]

QUIET_REAL_S = 2.0  # real: how long to look for an event that must not come
STALL_FINISH_S = 20  # simulated: the old execution's task.finish comes this long after


def _execution_state(exe_id: str) -> str | None:
    """command-control's record of the execution (`GET /v1/executions/{id}`, design.md §6.3)."""
    resp = cc.get_execution(exe_id)
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    body = resp.json()
    return str(body.get("state")) if isinstance(body, dict) else None


def test_tc65_retry_while_paused_is_refused_and_the_prompt_stays_open(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
    selections: op.Selections,
) -> None:
    sc = prompting.scenario("tc65a", ex_procs, ex_templates, standins, fault_injector)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC, names.OPERATOR_ACTION_TOPIC) as tap:
        seen = ex.Seen(tap, sc.s.scid)
        sc.s.publish([sc.c])
        notice = sc.prompt(seen)
        prompt_id = str(notice.data.get("prompt_id"))
        task_id = str(notice.data.get("task_id"))
        exe_id = str(notice.data.get("execution_id"))
        problems += op.ok_problems(op.pause([sc.s.scid]), "pause")
        selections.paused.add(sc.s.scid)
        r = op.respond(prompt_id, "retry")
        problems += op.refused_problems(r, op.PAUSED, "retry while paused")
        time.sleep(QUIET_REAL_S)
        if seen.cancels_of(exe_id):
            problems.append("the refused retry sent task.cancel")
        if op.records(tap, sc.s.scid, op.A_RESPOND):
            problems.append("the refused retry was recorded (prompt.respond)")
        if prompting.finish_of(seen, exe_id) is not None:
            problems.append("the prompting execution finished after the refused retry")
        state = _execution_state(exe_id)
        if state != "prompting":
            problems.append(f"command-control: execution {state!r}, expected prompting")
        if ui.page(ui.ACTIVE).by_id(ui.id_prompt(prompt_id)) is None:
            problems.append(f"after the refusal the prompt isn't open on the UI ({ui.ACTIVE})")
        r = op.respond(prompt_id, "cancel")
        problems += op.ok_problems(r, "cancel answer while paused")
        done = prompting.wait_complete(seen, task_id)
        finish = prompting.finish_of(seen, exe_id)
        if done is None or done.data.get("result") != "cancelled":
            problems.append(f"ask completed {None if done is None else done.data}")
        elif finish is None:
            problems.append("ask completed, but command-control never finished the execution")
        elif not prompting.after(done, finish):
            problems.append("ask completed before its execution's task.finish")
        if len(seen.cancels_of(exe_id)) != 1:
            problems.append(f"{len(seen.cancels_of(exe_id))} task.cancel, expected one")
        tasks = [r for r in seen.of(names.TASK_EXECUTE) if r.data.get("task_id") == task_id]
        if len(tasks) != 1:
            problems.append(f"{len(tasks)} task.execute for ask, expected one")
    assert not problems, "\n".join(problems)


def test_tc65_retry_accepted_before_a_pause_completes_cancelled(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    fault_injector: faults.Injector,
    selections: op.Selections,
) -> None:
    sc = prompting.scenario("tc65b", ex_procs, ex_templates, standins, fault_injector)
    fault_injector.stall(sc.s.scid, ex_procs["slowc"], "finish", STALL_FINISH_S)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC, names.OPERATOR_ACTION_TOPIC) as tap:
        seen = ex.Seen(tap, sc.s.scid)
        sc.s.publish([sc.c])
        notice = sc.prompt(seen)
        task_id = str(notice.data.get("task_id"))
        exe_id = str(notice.data.get("execution_id"))
        r = op.respond(str(notice.data.get("prompt_id")), "retry")
        problems += op.ok_problems(r, "retry while operating")
        problems += op.ok_problems(op.pause([sc.s.scid]), "pause right after the retry")
        paused_at = simtime.now()
        selections.paused.add(sc.s.scid)
        done = prompting.wait_complete(seen, task_id)
        finish = prompting.finish_of(seen, exe_id)
        assert finish is None or ex.at(finish) >= paused_at, (
            f"setup: the old execution finished at {simtime.fmt(ex.at(finish))}, before the "
            f"pause at {simtime.fmt(paused_at)}; the case wasn't reached"
        )
        if len(seen.cancels_of(exe_id)) != 1:
            problems.append(f"{len(seen.cancels_of(exe_id))} task.cancel, expected one")
        if finish is None:
            problems.append("no task.finish for the old execution")
        if done is None:
            problems.append("ask never completed")
        else:
            d = done.data
            if d.get("result") != "cancelled":
                problems.append(f"ask completed {d.get('result')!r}, expected cancelled")
            if not ex.contains(d.get("reason"), "retry refused", "paused"):
                problems.append(f"ask: reason {d.get('reason')!r}, expected 'retry refused: …'")
            if finish is not None and not prompting.after(done, finish):
                problems.append("ask completed before the old execution's task.finish")
        problems += op.ok_problems(op.unpause([sc.s.scid]), "resume")
        selections.paused.discard(sc.s.scid)
        ex.run_past(sc.c)
        tasks = [r for r in seen.of(names.TASK_EXECUTE) if r.data.get("task_id") == task_id]
        if len(tasks) != 1:
            problems.append(f"{len(tasks)} task.execute for ask, expected one (no retry)")
    assert not problems, "\n".join(problems)
