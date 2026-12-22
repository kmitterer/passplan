"""TC-25 (REQ-031): command-control goes quiet for 31 s: before `task.begin`, between steps,
and after `task.cancel`. One `task.stall` each, with `waiting_for` begin, advance and finish.
When it carries on, one `task.recover`. The task doesn't fail.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py). Contact
400 s, window AOS + 60 s to LOS - 60 s. command-control faults (design.md §6.7 `stall`,
`seconds` 31, simulated [assumed]) hold back one event of each task's execution:

| activity | procedure | stall | the watchdog (30 s) waits for |
|---|---|---|---|
| `A` | template, AOS, 10 s | `begin` | `task.begin`, from `task.execute` |
| `B` | template, AOS + 5 s, 20 s | `advance` | the step's `task.advance`, from `task.begin` |
| `C` | dynamic, a step every 10 s | `finish` | `task.finish`, from the `task.cancel` |

(`C` runs until it is cancelled at the window end.)

- `A` and `B`: one `task.stall` each (waiting_for `begin`, `advance`) about 30 s after the
  event it follows, then one `task.recover` when the held event arrives (before the task
  completes), and the task completes pass;
- `C`: no stall while it runs (a step every 10 s); one `task.stall` waiting_for `finish`
  about 30 s after its `task.cancel`; no `task.recover` (it completes instead, BD-88); it
  completes cancelled ("bound reached"), not fail;
- each stall and recover names the task (scid, task_id, execution_id) and a stall has
  `since` (event-catalog.md §2.3).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from support import executive as ex
from support import faults, kafka, names, rf

pytestmark = [pytest.mark.tc("TC-25"), pytest.mark.req("REQ-031")]

QUIET_S = 31
WATCHDOG_S = 30
TOL_S = 3.0  # the watchdog's own check interval on top of test-cases.md §1's 2 s [assumed]


def _one(recs: list[kafka.Record], what: str) -> tuple[kafka.Record | None, list[str]]:
    if len(recs) != 1:
        return None, [f"{what}: {len(recs)} published, expected one"]
    return recs[0], []


def _stall_problems(
    seen: ex.Seen, run: ex.TaskRun, waiting_for: str, after: datetime, recovers: bool, what: str
) -> list[str]:
    exe_id = run.execute.data.get("execution_id")
    stall, p = _one(seen.of(names.TASK_STALL, execution_id=exe_id), f"{what} task.stall")
    if stall is not None:
        d = stall.data
        if d.get("waiting_for") != waiting_for:
            p.append(f"{what}: waiting_for {d.get('waiting_for')!r}, expected {waiting_for!r}")
        if d.get("task_id") != run.execute.data.get("task_id"):
            p.append(f"{what}: stall names task {d.get('task_id')!r}")
        if not isinstance(d.get("since"), str):
            p.append(f"{what}: stall without since")
        p += ex.near(stall, after + timedelta(seconds=WATCHDOG_S), f"{what} stall", TOL_S)
    recs = seen.of(names.TASK_RECOVER, execution_id=exe_id)
    if recovers:
        rec, q = _one(recs, f"{what} task.recover")
        p += q
        if rec is not None and stall is not None and ex.at(rec) < ex.at(stall):
            p.append(f"{what}: recover before the stall")
        if rec is not None and run.complete is not None and ex.at(rec) > ex.at(run.complete):
            p.append(f"{what}: recover after the task completed")
    elif recs:
        p.append(f"{what}: {len(recs)} task.recover, expected none (it completed instead)")
    return p


def test_tc25_quiet_command_control_stalls_and_recovers(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    fault_injector: faults.Injector,
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc25",
        [
            ex.Act("A", ex_procs["sc"], "aos", 0, {"sleep_s": 1}),
            ex.Act("B", ex_procs["sc20"], "aos", 5, {"sleep_s": 1}),
        ],
    )
    s = rf.StandIn("tc25")
    standins.append(s)
    c_id = ex.add_dynamic(s.scid, ex_procs["tick"], {"sleep_s": 10}, list_cleanup)
    ex.wait_listed(s.scid, [c_id])
    fault_injector.stall(s.scid, ex_procs["sc"], "begin", QUIET_S)
    fault_injector.stall(s.scid, ex_procs["sc20"], "advance", QUIET_S)
    fault_injector.stall(s.scid, ex_procs["tick"], "finish", QUIET_S)
    c = ex.soon(s, t, 400)
    _, window_end = t.window_of(c)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        a, p = ex.task_run(seen, ce_id, "A")
        problems += p
        if a is not None:
            problems += _stall_problems(seen, a, "begin", ex.at(a.execute), True, "A")
            if a.result != "pass":
                problems.append(f"A completed {a.result!r} ({a.reason!r}), expected pass")
        b, p = ex.task_run(seen, ce_id, "B")
        problems += p
        if b is not None:
            begins = seen.of(names.TASK_BEGIN, execution_id=b.execute.data.get("execution_id"))
            if begins:
                problems += _stall_problems(seen, b, "advance", ex.at(begins[0]), True, "B")
            else:
                problems.append("B: no task.begin")
            if b.result != "pass":
                problems.append(f"B completed {b.result!r} ({b.reason!r}), expected pass")
        cr, p = ex.task_run(seen, ce_id, c_id)
        problems += p
        if cr is not None:
            if len(cr.cancels) != 1:
                problems.append(f"C: {len(cr.cancels)} task.cancel, expected one")
            else:
                problems += ex.near(cr.cancels[0], window_end, "C task.cancel (window end)")
                problems += _stall_problems(seen, cr, "finish", ex.at(cr.cancels[0]), False, "C")
            if cr.result != "cancelled" or not ex.contains(cr.reason, "bound reached"):
                problems.append(
                    f"C completed {cr.result!r} ({cr.reason!r}), expected cancelled, "
                    "'bound reached'"
                )
    assert not problems, "\n".join(problems)
