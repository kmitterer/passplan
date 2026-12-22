"""TC-16 (REQ-032, REQ-039): tasks are still running at LOS, at the end of the dynamic window
and at `contact.stop`. Each is sent `task.cancel` at its own bound, and completes as
cancelled ("bound reached").

**Stand-in:** a spacecraft of the tests' own and a template of the tests' own
(support/executive.py); contact 300 s, window AOS + 60 s to LOS - 60 s. Every task below
would run an hour (`sleep_s` 3600) but declares 10 s, so each fits when it starts:

| activity | kind, scope | starts | bound |
|---|---|---|---|
| `d1` | dynamic, spacecraft | window start | window end (LOS - 60 s) |
| `sc-late` | template, spacecraft, LOS - 30 s | LOS - 30 s | LOS |
| `gnd-late` | template, ground, LOS | when `sc-late` has completed | `contact.stop` |

For each: one `task.cancel` for its execution at its bound (within 2 s simulated), then one
`task.complete` with result `cancelled` and reason "bound reached". The next task starts
only once the cancelled one has completed (REQ-032). `d1` stays on the list (REQ-037: a
dynamic activity whose task doesn't pass stays listed), and the contact is graded fail.
"""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from support import executive as ex
from support import kafka, rf

pytestmark = [pytest.mark.tc("TC-16"), pytest.mark.req("REQ-032", "REQ-039")]

LIST_SETTLE_REAL_S = 5.0
FOREVER = {"sleep_s": 3600}


def _bound_problems(run: ex.TaskRun | None, bound: datetime, what: str) -> list[str]:
    if run is None:
        return []
    p: list[str] = []
    if len(run.cancels) != 1:
        p.append(f"{what}: {len(run.cancels)} task.cancel, expected one")
    else:
        p += ex.near(run.cancels[0], bound, f"{what}: task.cancel")
    if run.result != "cancelled" or not ex.contains(run.reason, "bound reached"):
        p.append(
            f"{what}: completed {run.result!r} ({run.reason!r}), expected cancelled, "
            "'bound reached'"
        )
    if run.complete is not None and ex.at(run.complete) < bound:
        p.append(f"{what}: completed before its bound")
    return p


def test_tc16_each_running_task_is_cancelled_at_its_own_bound(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc16",
        [
            ex.Act("sc-late", ex_procs["sc"], "los", -30, FOREVER),
            ex.Act("gnd-late", ex_procs["gnd"], "los", 0, FOREVER),
        ],
    )
    s = rf.StandIn("tc16")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], FOREVER, list_cleanup)
    ex.wait_listed(s.scid, [d1])
    c = ex.soon(s, t, 300)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        start, end = t.window_of(c)
        runs = {}
        for act in (d1, "sc-late", "gnd-late"):
            runs[act], p = ex.task_run(seen, ce_id, act)
            problems += p
        if runs[d1] is not None:
            problems += ex.near(runs[d1].execute, start, "d1 started (window start)")
        problems += _bound_problems(runs[d1], end, "d1 (window end)")
        if runs["sc-late"] is not None:
            problems += ex.near(runs["sc-late"].execute, t.act("sc-late").at(c), "sc-late started")
        problems += _bound_problems(runs["sc-late"], c.los, "sc-late (LOS)")
        problems += _bound_problems(runs["gnd-late"], ex.stop_at(c), "gnd-late (contact.stop)")
        problems += ex.concurrent(seen, {ce_id})
        problems += ex.grade_problems(
            seen, c, "fail", {"sc-late": "cancelled", "gnd-late": "cancelled"}
        )
    deadline = time.monotonic() + LIST_SETTLE_REAL_S
    while d1 not in ex.listed(s.scid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if d1 not in ex.listed(s.scid):
        problems.append(f"d1 {d1} is no longer listed")
    assert not problems, "\n".join(problems)
