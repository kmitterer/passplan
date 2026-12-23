"""TC-32 (REQ-036, REQ-047, REQ-704): the link drops 2 minutes before LOS. As TC-31 for the
tasks after the drop; earlier passes are kept.

Everything is real (support/passes.py), as in TC-31, with ground told to lose the signal
120 s before LOS (design.md §6.7 `drop-early`).

- `contact.start` at AOS - 2 min and `contact.stop` at LOS + 2 min, once each (REQ-036):
  the drop doesn't move them;
- ground's `signal.lose` for the contact about LOS - 120 s (REQ-704);
- every task that passed before the drop is still pass in `contact.complete`;
- every spacecraft task that starts after the drop completes fail or cancelled, with a
  reason (`tx-off` at LOS - 30 s is one);
- `contact.complete`: fail (REQ-047); a dynamic activity that didn't pass is still listed.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, linkfaults, names, passes, simtime

pytestmark = [
    pytest.mark.tc("TC-32"),
    pytest.mark.req("REQ-036", "REQ-047", "REQ-704"),
    pytest.mark.slow,
]  # slow (#49): runs to a real contact at 10x, about 5 to 7 min real

DROP_BEFORE_LOS_S = 120


def test_tc32_link_drops_two_minutes_before_los(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    fault_injector: faults.Injector,
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    c = passes.pick_nominal(simtime.now())
    passes.storage_ok(c, report, "TC-32")
    heater = ex.add_dynamic(c.scid, "set-heater", linkfaults.HEATER, list_cleanup, position=0)
    drop = c.los - timedelta(seconds=DROP_BEFORE_LOS_S)
    simtime.advance_to(ex.start_at(c) - timedelta(seconds=40), then_speed=10)
    fault_injector.drop_early(c.scid, c.contact_id, DROP_BEFORE_LOS_S)
    with kafka.Tap(*passes.TOPICS) as tap:
        seen = ex.Seen(tap, c.scid)
        passes.run_through(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        loses = [r for r in linkfaults.signals(tap, c) if r.type == names.SIGNAL_LOSE]
        if len(loses) != 1:
            problems.append(f"{len(loses)} signal.lose for the contact, expected one")
        else:
            problems += ex.near(loses[0], drop, "signal.lose (LOS - 120 s)")
        all_tasks = linkfaults.tasks(seen, ce_id)
        passed_before = {
            x["activity_id"]
            for x in all_tasks
            if x["completes"]
            and x["completes"][0].data.get("result") == "pass"
            and ex.at(x["completes"][0]) < drop
        }
        if not passed_before:
            problems.append("nothing passed before the drop; the test can't check it kept them")
        after = [
            x for x in all_tasks if x["scope"] == "spacecraft" and linkfaults.started_after(x, drop)
        ]
        if not any(x["activity_id"] == "tx-off" for x in after):
            problems.append("tx-off didn't start after the drop")
        for x in after:
            problems += linkfaults.unhappy_problems(x, x["activity_id"])
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if len(done) == 1:
            d = done[0].data
            if d.get("result") != "fail":
                problems.append(f"graded {d.get('result')!r}, expected fail")
            outcome = ex.outcomes(done[0])
            for aid in passed_before:
                if aid in outcome and outcome[aid].get("result") != "pass":
                    problems.append(f"{aid} passed before the drop, graded {outcome[aid]}")
        heater_done = seen.of(names.ACTIVITY_COMPLETE, activity_id=heater)
    if not heater_done and heater not in ex.listed(c.scid):
        problems.append("set-heater didn't pass but left the list")
    assert not problems, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)
