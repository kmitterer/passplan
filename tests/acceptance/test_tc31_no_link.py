"""TC-31 (REQ-036, REQ-047, REQ-704): the ground link never comes up. Contact times don't
move. Spacecraft tasks fail or are cancelled with reasons. Grade fail. Unfinished dynamic
activities stay on the list.

Everything is real (support/passes.py): the next `nominal` contact of a spacecraft whose
transmitter is off, with `set-heater` (`{"state": "on"}`) put at the top of its list as an
operator. Before it, ground is told never to acquire the signal for that contact
(design.md §6.7 `no-link`).

- `contact.start` at AOS - 2 min and `contact.stop` at LOS + 2 min, once each (REQ-036);
- ground publishes no `signal.acquire` for the contact (REQ-704);
- every spacecraft task of the contact completes fail or cancelled, with a reason; none
  passes;
- `contact.complete`: fail (REQ-047);
- `set-heater` gets no `activity.complete` and is still listed afterwards (REQ-037).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, linkfaults, names, passes, simtime

pytestmark = [
    pytest.mark.tc("TC-31"),
    pytest.mark.req("REQ-036", "REQ-047", "REQ-704"),
    pytest.mark.slow,
]  # slow (#49): runs to a real contact at 10x, about 3 to 5 min real


def test_tc31_link_never_comes_up(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    fault_injector: faults.Injector,
    list_cleanup: list[tuple[str, str]],
) -> None:
    c = passes.pick_nominal(simtime.now())
    heater = ex.add_dynamic(c.scid, "set-heater", linkfaults.HEATER, list_cleanup, position=0)
    simtime.advance_to(ex.start_at(c) - timedelta(seconds=40), then_speed=10)
    fault_injector.no_link(c.scid, c.contact_id)
    with kafka.Tap(*passes.TOPICS) as tap:
        seen = ex.Seen(tap, c.scid)
        passes.run_through(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        sig = linkfaults.signals(tap, c)
        if any(r.type == names.SIGNAL_ACQUIRE for r in sig):
            problems.append("ground acquired the signal despite the no-link fault")
        sc_tasks = [x for x in linkfaults.tasks(seen, ce_id) if x["scope"] == "spacecraft"]
        for x in sc_tasks:
            problems += linkfaults.unhappy_problems(x, x["activity_id"])
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done and done[0].data.get("result") != "fail":
            problems.append(f"graded {done[0].data.get('result')!r}, expected fail")
        if seen.of(names.ACTIVITY_COMPLETE, activity_id=heater):
            problems.append("set-heater got an activity.complete")
    if heater not in ex.listed(c.scid):
        problems.append("set-heater left the list")
    assert not problems, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)
