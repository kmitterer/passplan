"""TC-15 (REQ-021, REQ-024): a constraint is false, then one is true but its telemetry is
11 s old. Neither task starts; the reason names the constraint and the value seen.
Template: cancelled. Dynamic: stays on the list.

**Stand-in:** a spacecraft of the tests' own, a template of the tests' own
(support/executive.py), and that spacecraft's telemetry published as command-control
publishes it (`command-control.spacecraft-state.report.v1`, design.md §6.3), every 0.1 s
(real) by a stand-in (`kafka.Ticker`): the emulators have no vehicle for a stand-in SCID,
and a stand-in makes the age of a value exact. [stand-in]

| until | `battery_soc` | `sampled_at` |
|---|---|---|
| AOS + 100 s | 5 | now (fresh) |
| then | 80 | now - 11 s (true, but older than 10 s) |

The constrained procedure needs `battery_soc >= 20`. Contact 300 s, window AOS + 60 s to
LOS - 60 s:

- template `con-false` (constrained) at AOS + 10 s: the value is 5, so it never starts and
  completes as cancelled with a reason naming `battery_soc` and 5;
- template `con-stale` (constrained) at LOS - 40 s: the value is 80 but 11 s old, which
  counts as false (design.md §4.4), so it never starts and completes as cancelled with a
  reason naming `battery_soc` and 80;
- dynamic `d1` (constrained) first on the list, `d2` (unconstrained) second: `d1` never
  starts and stays on the list all through the window, under both kinds of telemetry; `d2`
  runs at the window start (REQ-035: the first that passes the checks).

A dynamic activity's reason has no event of its own in increment 4 (the forecast that shows
it comes in increment 6), so the reason is checked for the template activities.
"""

from __future__ import annotations

import re
import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime

pytestmark = [pytest.mark.tc("TC-15"), pytest.mark.req("REQ-021", "REQ-024")]

STALE_S = 11.0
LIST_SETTLE_REAL_S = 5.0


def _names_value(reason: object, value: str) -> bool:
    text = str(reason or "")
    return "battery_soc" in text and re.search(rf"\b{value}(\.0+)?\b", text) is not None


def test_tc15_false_and_stale_constraints_stop_tasks_with_the_reason(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc15",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("con-false", ex_procs["con"], "aos", 10),
            ex.Act("con-stale", ex_procs["con"], "los", -40),
        ],
    )
    s = rf.StandIn("tc15")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["con"], {}, list_cleanup)
    d2 = ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup)
    ex.wait_listed(s.scid, [d1, d2])
    c = ex.soon(s, t, 300)
    switch = c.aos + timedelta(seconds=100)

    def report() -> dict:
        now = simtime.now()
        if now < switch:
            return ex.state_report(s.scid, {"battery_soc": 5}, now)
        return ex.state_report(s.scid, {"battery_soc": 80}, now - timedelta(seconds=STALE_S))

    with (
        kafka.Ticker(names.STATE_TOPIC, s.scid, report),
        kafka.Tap(*ex.TOPICS) as tap,
    ):
        seen = ex.Seen(tap, s.scid)
        time.sleep(ex.SETTLE_REAL_S)  # the first reports are in before the contact is built
        s.publish([c])
        ex.run_past(c)
    ce_id, problems = ex.lifecycle_problems(seen, c)
    assert ce_id, "\n".join(problems)
    for act in ("con-false", "con-stale", d1):
        if seen.execute_of(ce_id, act):
            problems.append(f"{act}: task.execute published")
    run, p = ex.task_run(seen, ce_id, d2)
    problems += p
    if run is not None:
        problems += ex.near(run.execute, t.window_of(c)[0], "d2 started (window start)")
    problems += ex.grade_problems(
        seen, c, "fail", {"gep-check": "pass", "con-false": "cancelled", "con-stale": "cancelled"}
    )
    done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
    if done:
        out = ex.outcomes(done[0])
        for act, value in (("con-false", "5"), ("con-stale", "80")):
            why = out.get(act, {}).get("reason")
            if not _names_value(why, value):
                problems.append(f"{act}: reason {why!r} doesn't name battery_soc and {value}")
    deadline = time.monotonic() + LIST_SETTLE_REAL_S
    while d1 not in ex.listed(s.scid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if d1 not in ex.listed(s.scid):
        problems.append(f"d1 {d1} is no longer listed")
    assert not problems, "\n".join(problems)
