"""TC-14 (REQ-022, REQ-035, REQ-047): the first dynamic activity is too long for the window;
the second fits. The second runs; the first stays on the list; grade pass.

**Stand-in:** a spacecraft of the tests' own, a template of the tests' own
(support/executive.py) with `gep-check` at AOS - 30 s, `archive-telemetry` at LOS and a
dynamic window of 180 s (AOS + 60 s to AOS + 240 s), contact 360 s long. The spacecraft's
dynamic list, through passplan-administrator's API: `d1` first, a procedure expected to take
600 s; `d2` second, 10 s.

Time fit is `now + expected_duration_s + 5 s <= bound` (REQ-022, design.md §4.8): at the
window start `d1` needs 605 s of the 180 left; `d2` needs 15 s, and fits with 165 s to spare.

- `d1` never gets a `task.execute` (it doesn't fit before the window ends, REQ-022), and is
  still on the list after the contact (REQ-024: a dynamic activity that fails a check stays
  listed).
- `d2` starts at the window start (the AOS phase is done by then), passes, gets one
  `activity.complete` and leaves the list (REQ-037).
- Graded pass: `d1` never started, so it doesn't count (REQ-047).
"""

from __future__ import annotations

import time

import pytest

from support import executive as ex
from support import kafka, names, rf

pytestmark = [pytest.mark.tc("TC-14"), pytest.mark.req("REQ-022", "REQ-035", "REQ-047")]

LIST_SETTLE_REAL_S = 5.0  # design.md §5.5: a list change is published within 2 s; tests allow 5


def test_tc14_too_long_dynamic_activity_stays_listed_and_the_next_one_runs(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc14",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
        ],
        window=(("aos", 60), ("aos", 240)),
    )
    s = rf.StandIn("tc14")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["long"], {}, list_cleanup)
    d2 = ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup)
    ex.wait_listed(s.scid, [d1, d2])
    c = ex.soon(s, t, 360)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        if seen.execute_of(ce_id, d1):
            problems.append("d1 (600 s, doesn't fit the 180 s window) was started")
        run, p = ex.task_run(seen, ce_id, d2)
        problems += p
        if run is not None:
            start, _ = t.window_of(c)
            problems += ex.near(run.execute, start, "d2 started (window start)")
            if run.result != "pass":
                problems.append(f"d2: {run.result} ({run.reason})")
            if run.execute.data.get("kind") != "dynamic":
                problems.append(f"d2's task.execute kind {run.execute.data.get('kind')!r}")
        done = seen.of(names.ACTIVITY_COMPLETE, activity_id=d2)
        if len(done) != 1:
            problems.append(f"d2: {len(done)} activity.complete, expected one")
        if seen.of(names.ACTIVITY_COMPLETE, activity_id=d1):
            problems.append("d1: activity.complete published")
        problems += ex.grade_problems(seen, c, "pass", {a.activity_id: "pass" for a in t.acts})
    deadline = time.monotonic() + LIST_SETTLE_REAL_S
    while ex.listed(s.scid) != [d1] and time.monotonic() < deadline:
        time.sleep(0.2)
    if ex.listed(s.scid) != [d1]:
        problems.append(f"list after the contact {ex.listed(s.scid)}, expected only d1 {d1}")
    assert not problems, "\n".join(problems)
