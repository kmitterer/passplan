"""TC-04 (REQ-004): a contact names a contact type that has no template. Contact rejected,
alert raised, no task started.

**Stand-in:** one snapshot for a spacecraft of the tests' own (support/rf.py) with two
contacts: X of a type that has no template (never written), AOS 150 s ahead, and Y of type
`nominal` an hour ahead. Then:

- an `alert.raise` with code `template-missing` naming X in `refs.contact_id`
  (event-catalog.md §2.4), within 5 s;
- `GET /v1/contacts/{X}` shows `rejected` (REQ-004 says rejected; the model's
  ContactExecutionStates has `rejected`);
- the clock runs past X's LOS + 2 min: nothing is started for X, no `contact.start`,
  `contact.stop`, `contact.complete` or `task.execute`;
- Y, in the same snapshot, is `scheduled`: the missing template rejects only its contact.

A `contact.reject` for X is allowed but not required: event-catalog.md §2.3 describes
`contact.reject` for overlaps only (BD-09), while passplan-executive also publishes one, with
`reason` `template-missing`, here. TC-04 says only "contact rejected", which both satisfy.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import content, kafka, names, rf, simtime
from support import executive as ex

pytestmark = [pytest.mark.tc("TC-04"), pytest.mark.req("REQ-004")]

WITHIN_REAL_S = 5.0


def test_tc04_a_contact_without_template_is_rejected_and_nothing_starts(
    stack_ready: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    s = rf.StandIn("tc04")
    standins.append(s)
    missing = content.new_id("no-such-type")
    now = simtime.now()
    x = s.contact(now + timedelta(seconds=150), now + timedelta(seconds=270), contact_type=missing)
    y = s.contact(
        now + timedelta(hours=1), now + timedelta(hours=1, minutes=8), contact_type="nominal"
    )
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([x, y])
        seen.wait(names.ALERT_RAISE, WITHIN_REAL_S)
        alerts = [
            a
            for a in seen.alerts("template-missing")
            if ex.refs(a).get("contact_id") == x.contact_id
        ]
        if len(alerts) != 1:
            problems.append(
                f"{len(alerts)} template-missing alerts naming {x.contact_id}, expected one "
                f"(alerts seen: {[a.data for a in seen.alerts()]})"
            )
        else:
            problems += kafka.envelope_problems(
                alerts[0], type_=names.ALERT_RAISE, source=ex.APP, key=s.scid, subject=s.scid
            )
        ok, body = ex.wait_contact(x.contact_id, lambda b: ex.state_of(b) == "rejected", 5)
        if not ok:
            problems.append(f"GET {x.contact_id}: state {ex.state_of(body)!r}, expected rejected")
        ok, body = ex.wait_contact(y.contact_id, lambda b: ex.state_of(b) == "scheduled", 5)
        if not ok:
            problems.append(f"GET {y.contact_id}: state {ex.state_of(body)!r}, expected scheduled")

        ex.run_until(ex.stop_at(x) + timedelta(seconds=10))
        for t, recs in ex.contact_events(seen, x.contact_id).items():
            # TC-04 forbids starting anything; a `contact.reject` telling Mission Planning
            # the contact was rejected is allowed (at most one), see the module docstring.
            if t == names.CONTACT_REJECT:
                if len(recs) > 1:
                    problems.append(f"{x.contact_id}: {len(recs)} {t}, expected at most one")
            elif recs:
                problems.append(f"{x.contact_id}: {len(recs)} {t}")
        if seen.executes():
            problems.append(f"task.execute: {[r.data for r in seen.executes()]}")
        if seen.of(names.ACTIVITY_COMPLETE):
            problems.append("activity.complete published")
    assert not problems, "\n".join(problems)
