"""TC-24 (REQ-035, REQ-037): a dynamic activity fails. It is not started again automatically
in this contact; the next one runs; it is tried in the next contact. An operator can start
it by hand in this one.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py), with only
a ground activity (`gep`, AOS - 30 s). The list: `d1` (spacecraft, 10 s), `d2`
(spacecraft, 20 s). A command-control fault fails step 1 of `d1`'s procedure twice
(design.md §6.7 `fail-step` with `count` 2): its automatic run and the operator's run in
contact 1. Contact 1: 400 s; contact 2: 300 s, AOS₂ = LOS₁ + 240 s.

- contact 1: `d1` starts at the window start and fails; `d2` starts when it has completed
  and passes (BD-77); nothing starts `d1` again automatically (no other `task.execute` for
  it before the operator's request at AOS₁ + 150 s);
- the operator's start of `d1` (AOS₁ + 150 s) is accepted (200) and gives one more
  `task.execute` for `d1`, not before the request (it fails, as the fault says);
- `d1` stays listed after contact 1; `d2` doesn't;
- contact 2: `d1` starts at the window start and passes; one `activity.complete`; it leaves
  the list.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, names, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.tc("TC-24"), pytest.mark.req("REQ-035", "REQ-037")]


def test_tc24_failed_dynamic_activity_waits_for_the_next_contact(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    fault_injector: faults.Injector,
) -> None:
    t = ex.add_template(
        ex_templates, "tc24", [ex.Act("gep", ex_procs["gnd"], "aos", -30, {"sleep_s": 5})]
    )
    s = rf.StandIn("tc24")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    d2 = ex.add_dynamic(s.scid, ex_procs["sc20"], {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(s.scid, [d1, d2])
    fault_injector.fail_step(s.scid, ex_procs["sc"], 1, count=2)
    first = ex.soon(s, t, 400)
    aos2 = first.los + timedelta(seconds=240)
    second = s.contact(aos2, aos2 + timedelta(seconds=300), contact_type=t.contact_type)
    w1, _ = t.window_of(first)
    w2, _ = t.window_of(second)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        ex.run_until(first.aos + timedelta(seconds=150))
        asked = simtime.now()
        r = op.start(first.contact_id, d1)
        problems += op.ok_problems(r, "operator start of d1 in contact 1")
        ex.run_until(ex.stop_at(first) + timedelta(seconds=10))
        ce1, p = ex.lifecycle_problems(seen, first)
        problems += p
        assert ce1, "\n".join(problems)
        runs = seen.execute_of(ce1, d1)
        if len(runs) != 2:
            problems.append(
                f"contact 1: {len(runs)} task.execute for d1, expected 2 (auto, operator)"
            )
        if runs:
            problems += ex.near(runs[0], w1, "contact 1: d1 started at the window start")
            done = seen.completes_of(str(runs[0].data.get("task_id")))
            if not done or done[0].data.get("result") != "fail":
                problems.append("contact 1: d1's first task didn't complete as fail")
        if len(runs) >= 2 and ex.at(runs[1]) < asked - timedelta(seconds=ex.TOL_S):
            problems.append(
                f"contact 1: d1 started again at {simtime.fmt(ex.at(runs[1]))}, before the "
                f"operator asked ({simtime.fmt(asked)})"
            )
        run2, p = ex.task_run(seen, ce1, d2)
        problems += p
        if run2 is not None:
            if run2.result != "pass":
                problems.append(f"contact 1: d2 completed {run2.result!r}")
            if runs:
                first_done = seen.completes_of(str(runs[0].data.get("task_id")))
                if first_done:
                    problems += ex.near(run2.execute, ex.at(first_done[0]), "d2 after d1 failed")
        listed = ex.listed(s.scid)
        if d1 not in listed:
            problems.append("after contact 1: d1 left the list")
        if d2 in listed:
            problems.append("after contact 1: d2 still listed")

        ex.run_past(second)
        ce2, p = ex.lifecycle_problems(seen, second)
        problems += p
        if ce2:
            again, p = ex.task_run(seen, ce2, d1)
            problems += p
            if again is not None:
                problems += ex.near(again.execute, w2, "contact 2: d1 at the window start")
                if again.result != "pass":
                    problems.append(f"contact 2: d1 completed {again.result!r} ({again.reason!r})")
        if len(seen.of(names.ACTIVITY_COMPLETE, activity_id=d1)) != 1:
            problems.append("not one activity.complete for d1")
    if d1 in ex.listed(s.scid):
        problems.append("after contact 2: d1 still listed")
    assert not problems, "\n".join(problems)
