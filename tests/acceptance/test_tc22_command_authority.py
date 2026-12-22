"""TC-22 (REQ-028): as TC-21, but the first contact's spacecraft task never confirms its
cancel at LOS. The second contact's ground tasks run. Its spacecraft tasks don't start, an
operator's start is refused, and an alert is raised. Once the confirmation arrives they
start late if they still fit.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py). Contact 1
on SVB-1 (240 s), contact 2 on FBK-1 with AOS₂ = LOS₁ + 60 s (300 s). The template:

| activity | procedure | starts | |
|---|---|---|---|
| `setup` | ground, 5 s | AOS - 30 s | |
| `sc-late` | spacecraft, declares 20 s | LOS - 30 s | runs 180 s (`sleep_s`) |
| `sc-early` | spacecraft, 10 s | AOS | |

and one dynamic spacecraft activity `d1`, listed once contact 1's dynamic window has
closed (LOS₁ - 50 s), so only contact 2 has it. A command-control fault
(design.md §6.7 `ignore-cancel`) makes contact 1's `sc-late` ignore its `task.cancel` at
LOS₁: it carries on and finishes about LOS₁ + 150 s (= AOS₂ + 90 s), after contact 1's
`contact.stop` (LOS₁ + 120 s), so contact 1 completes the task as cancelled without the
confirmation (BD-59), and the spacecraft still has a procedure running (BD-90).

- contact 2's `setup` starts at AOS₂ - 30 s (ground tasks aren't affected);
- no spacecraft task of contact 2 starts before command-control's `task.finish` of
  contact 1's `sc-late` execution;
- an operator's start of `sc-early` at AOS₂ + 20 s is refused, 409
  `another-contact-commanding` (design.md §4.9);
- a `contact-held-up` alert for the spacecraft (design.md §4.5, BD-90);
- after the finish, `sc-early` starts (late, it still fits) and passes, then `d1` runs.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, names, rf
from support import operator as op

pytestmark = [pytest.mark.tc("TC-22"), pytest.mark.req("REQ-028")]

LATE_RUN_S = 180


def test_tc22_unconfirmed_cancel_holds_up_the_next_contacts_spacecraft_tasks(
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
        "tc22",
        [
            ex.Act("setup", ex_procs["gnd"], "aos", -30, {"sleep_s": 5}),
            ex.Act("sc-early", ex_procs["sc"], "aos", 0, {"sleep_s": 2}),
            ex.Act("sc-late", ex_procs["sc20"], "los", -30, {"sleep_s": LATE_RUN_S}),
        ],
    )
    s = rf.StandIn("tc22")
    standins.append(s)
    first = ex.soon(s, t, 240, antenna="SVB-1")
    aos2 = first.los + timedelta(seconds=60)
    second = s.contact(aos2, aos2 + timedelta(seconds=300), "FBK-1", t.contact_type)
    fault_injector.ignore_cancel(s.scid, ex_procs["sc20"])  # contact 1's sc-late
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        # d1 is listed after contact 1's dynamic window has closed, so only contact 2 has it.
        ex.run_until(first.los - timedelta(seconds=50))
        d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
        ex.run_until(second.aos + timedelta(seconds=20))
        r = op.start(second.contact_id, "sc-early")
        problems += op.refused_problems(r, op.ANOTHER_CONTACT, "operator start of sc-early")
        ex.run_past(first, second)

        ce1, p = ex.lifecycle_problems(seen, first)
        problems += p
        ce2, p = ex.lifecycle_problems(seen, second)
        problems += p
        assert ce1, "\n".join(problems)
        assert ce2, "\n".join(problems)
        late, p = ex.task_run(seen, ce1, "sc-late")
        problems += p
        finish = None
        if late is not None:
            if len(late.cancels) != 1:
                problems.append(f"contact 1 sc-late: {len(late.cancels)} task.cancel")
            else:
                problems += ex.near(late.cancels[0], first.los, "contact 1 sc-late task.cancel")
            exe_id = late.execute.data.get("execution_id")
            fins = seen.of(names.TASK_FINISH, execution_id=exe_id)
            finish = fins[0] if fins else None
            if finish is None:
                problems.append("contact 1 sc-late: command-control never finished it")
            elif ex.at(finish) <= ex.stop_at(first):
                problems.append(
                    f"contact 1 sc-late finished at {ex.at(finish)}, before contact.stop: "
                    "the test didn't hold the spacecraft long enough"
                )
            if late.result != "cancelled":
                problems.append(f"contact 1 sc-late completed {late.result!r}, expected cancelled")
        setup, p = ex.task_run(seen, ce2, "setup")
        problems += p
        if setup is not None:
            problems += ex.near(setup.execute, t.act("setup").at(second), "contact 2 setup")
        early, p = ex.task_run(seen, ce2, "sc-early")
        problems += p
        if finish is not None:
            for r2 in seen.executes(ce2):
                if r2.data.get("activity_id") == "setup":
                    continue
                if ex.at(r2) < ex.at(finish):
                    problems.append(
                        f"contact 2 {r2.data.get('activity_id')} started before contact 1's "
                        "spacecraft task finished"
                    )
            if early is not None:
                problems += ex.near(early.execute, ex.at(finish), "sc-early's late start")
        if early is not None and early.result != "pass":
            problems.append(f"contact 2 sc-early completed {early.result!r} ({early.reason!r})")
        dyn, p = ex.task_run(seen, ce2, d1)
        problems += p
        if dyn is not None and dyn.result != "pass":
            problems.append(f"contact 2 d1: completed {dyn.result!r}")
        held_up = seen.alerts("contact-held-up")
        if not held_up:
            problems.append("no contact-held-up alert")
    assert not problems, "\n".join(problems)
