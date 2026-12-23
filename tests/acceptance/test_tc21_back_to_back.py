"""TC-21 (REQ-032): two contacts of one spacecraft on different antennas, 60 s apart. The
first's teardown and the second's setup run at the same time, and neither is delayed.

**Stand-in:** a spacecraft of the tests' own and a template of the tests' own
(support/executive.py) with two ground activities: `setup` at AOS - 30 s (runs 5 s) and
`teardown` at LOS (runs 60 s; declares 10 s). Contact 1 on SVB-1, contact 2 on FBK-1 with
AOS₂ = LOS₁ + 60 s, so contact 2's `setup` is due at LOS₁ + 30 s while contact 1's
`teardown` still runs (until about LOS₁ + 60 s).

- `teardown` of contact 1 starts at LOS₁ and `setup` of contact 2 at AOS₂ - 30 s (each
  within 2 s simulated): neither waits for the other, because ground tasks of overlapping
  contact windows may run at the same time (BD-15, REQ-032).
- The two executions overlap: contact 2's `setup` starts before contact 1's `teardown`
  completes.
- Both contacts are graded pass.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, rf

pytestmark = [pytest.mark.tc("TC-21"), pytest.mark.req("REQ-032")]


def test_tc21_teardown_and_setup_of_back_to_back_contacts_overlap(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc21",
        [
            ex.Act("setup", ex_procs["gnd"], "aos", -30, {"sleep_s": 5}),
            ex.Act("teardown", ex_procs["gnd"], "los", 0, {"sleep_s": 60}),
        ],
    )
    s = rf.StandIn("tc21")
    standins.append(s)
    first = ex.soon(s, t, 240, antenna="SVB-1")
    aos2 = first.los + timedelta(seconds=60)
    second = s.contact(aos2, aos2 + timedelta(seconds=240), "FBK-1", t.contact_type)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        ex.run_past(first, second)
        problems: list[str] = []
        ces = {}
        for c in (first, second):
            ces[c.contact_id], p = ex.lifecycle_problems(seen, c)
            problems += p
        assert all(ces.values()), "\n".join(problems)
        teardown, p = ex.task_run(seen, str(ces[first.contact_id]), "teardown")
        problems += p
        setup, p = ex.task_run(seen, str(ces[second.contact_id]), "setup")
        problems += p
        if teardown is not None and setup is not None:
            problems += ex.near(teardown.execute, first.los, "contact 1 teardown started (LOS₁)")
            problems += ex.near(
                setup.execute, t.act("setup").at(second), "contact 2 setup started (AOS₂ - 30 s)"
            )
            if teardown.complete is not None and ex.at(teardown.complete) <= ex.at(setup.execute):
                problems.append("contact 1's teardown completed before contact 2's setup started")
        for c in (first, second):
            problems += ex.grade_problems(seen, c, "pass", {"setup": "pass", "teardown": "pass"})
    assert not problems, "\n".join(problems)
