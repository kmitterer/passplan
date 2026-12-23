"""TC-03 (REQ-009): two contacts of one spacecraft overlap. `contact.reject` naming both,
and an operator alert; contacts that only touch (LOS of one = AOS of the next) are accepted.

**Stand-in:** snapshots for spacecraft of the tests' own (support/rf.py), the contacts an
hour ahead and of type `nominal` (so only the overlap can be wrong):

- Overlapping: the second contact's AOS is 1 s before the first one's LOS. The later one is
  rejected (BD-09: the second of the pair):
  `contact.reject` with `contact_id` and `overlapped_contact_id`, an `alert.raise` with code
  `contact-rejected` (event-catalog.md §2.4), and `GET /v1/contacts/{id}` shows `rejected`;
  the first contact stays `scheduled`.
- Touching: the second contact's AOS equals the first one's LOS. Both `scheduled`, no
  `contact.reject`, no alert.
- Changed 2026-12-22 (BD-105, D-39; REQ-009's re-check, REQ-003): the second rejected (1 s
  overlap), then a newer schedule leaves the first out. The first is `cancelled`; the second,
  still ahead, gets a new `scheduled` contact execution (a `contact_execution_id` other than
  the one in `contact.reject`) within 5 s (real), with no new `contact.reject` and no new
  `contact-rejected` alert, and runs: `contact.start` and `contact.stop` at its times naming
  the new execution, graded pass. Its own stand-in spacecraft, with a template of the tests'
  own (support/executive.py) so the contact can run without a vehicle, and the contacts a few
  minutes ahead so the second runs soon. The TC's "rejected again" (overlap, touch, overlap)
  is shortened to one overlap: the rule doesn't depend on how the rejection came about.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime

pytestmark = [pytest.mark.tc("TC-03"), pytest.mark.req("REQ-009")]

REPLACED_WITHIN_REAL_S = 5.0  # as TC-02's changes (REQ-007's bound)

WITHIN_REAL_S = 5.0
QUIET_REAL_S = 3.0  # how long the test looks for an event that must not come


def _pair(s: rf.StandIn, gap_s: float) -> tuple[rf.Contact, rf.Contact]:
    aos = simtime.now() + timedelta(hours=1)
    first = s.contact(aos, aos + timedelta(minutes=8), contact_type="nominal")
    second_aos = first.los + timedelta(seconds=gap_s)
    second = s.contact(second_aos, second_aos + timedelta(minutes=8), contact_type="nominal")
    return first, second


def test_tc03_an_overlapping_contact_is_rejected_with_an_alert(
    stack_ready: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    s = rf.StandIn("tc03-overlap")
    standins.append(s)
    first, second = _pair(s, -1)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        rejects = seen.wait(names.CONTACT_REJECT, WITHIN_REAL_S)
        alerts = [
            a
            for a in seen.wait(names.ALERT_RAISE, WITHIN_REAL_S)
            if a.data.get("code") == "contact-rejected"
        ]
    if len(rejects) != 1:
        problems.append(f"{len(rejects)} contact.reject, expected one")
    else:
        r = rejects[0]
        problems += kafka.envelope_problems(
            r, type_=names.CONTACT_REJECT, source=ex.APP, key=s.scid, subject=s.scid
        )
        named = {r.data.get("contact_id"), r.data.get("overlapped_contact_id")}
        if named != {first.contact_id, second.contact_id}:
            problems.append(f"contact.reject names {named}, expected both contacts")
        if r.data.get("contact_id") != second.contact_id:
            problems.append(
                f"contact.reject rejects {r.data.get('contact_id')}, expected the later one "
                f"{second.contact_id} (BD-09)"
            )
        if not r.data.get("contact_execution_id"):
            problems.append("contact.reject has no contact_execution_id")
        if r.data.get("reason") != "overlap":
            problems.append(f"contact.reject reason {r.data.get('reason')!r}, expected 'overlap'")
    if len(alerts) != 1:
        problems.append(f"{len(alerts)} alert.raise with code contact-rejected, expected one")
    else:
        a = alerts[0]
        problems += kafka.envelope_problems(
            a, type_=names.ALERT_RAISE, source=ex.APP, key=s.scid, subject=s.scid
        )
        if ex.refs(a).get("contact_id") not in {first.contact_id, second.contact_id}:
            problems.append(f"alert refs {ex.refs(a)} name neither contact")
        if not a.data.get("alert_id") or not a.data.get("severity") or not a.data.get("message"):
            problems.append(f"alert lacks alert_id, severity or message: {a.data}")
    ok, body = ex.wait_contact(second.contact_id, lambda x: ex.state_of(x) == "rejected", 5)
    if not ok:
        problems.append(f"GET {second.contact_id}: state {ex.state_of(body)!r}, expected rejected")
    if ex.state_of(ex.contact(first.contact_id)) != "scheduled":
        problems.append(f"{first.contact_id} is not scheduled")
    assert not problems, "\n".join(problems)


def test_tc03_contacts_that_only_touch_are_accepted(
    stack_ready: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    s = rf.StandIn("tc03-touch")
    standins.append(s)
    first, second = _pair(s, 0)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        for c in (first, second):
            ok, body = ex.wait_contact(
                c.contact_id, lambda x: ex.state_of(x) == "scheduled", WITHIN_REAL_S
            )
            if not ok:
                problems.append(f"{c.contact_id}: state {ex.state_of(body)!r}, expected scheduled")
        seen.wait(names.CONTACT_REJECT, QUIET_REAL_S)
        if seen.of(names.CONTACT_REJECT):
            problems.append(f"contact.reject: {[r.data for r in seen.of(names.CONTACT_REJECT)]}")
        if seen.alerts():
            problems.append(f"alerts: {[r.data for r in seen.alerts()]}")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-003")
def test_tc03_a_rejected_contact_is_accepted_when_the_overlap_goes(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(ex_templates, "tc03back", [ex.Act("gnd", ex_procs["gnd"], "aos", 10)])
    s = rf.StandIn("tc03-back")
    standins.append(s)
    aos = simtime.now() + timedelta(minutes=5)
    first = s.contact(aos, aos + timedelta(minutes=2), contact_type=t.contact_type)
    second_aos = first.los - timedelta(seconds=1)
    second = s.contact(second_aos, second_aos + timedelta(minutes=3), contact_type=t.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        rejects = seen.wait(names.CONTACT_REJECT, WITHIN_REAL_S)
        assert len(rejects) == 1, f"setup: {len(rejects)} contact.reject, expected one"
        rejected_ce = rejects[0].data.get("contact_execution_id")
        ok, body = ex.wait_contact(second.contact_id, lambda x: ex.state_of(x) == "rejected", 5)
        assert ok, f"setup: {second.contact_id} not rejected: {body!r}"
        alerts_before = len(seen.alerts("contact-rejected"))
        s.publish([second])
        ok, body = ex.wait_contact(
            first.contact_id, lambda x: ex.state_of(x) == "cancelled", REPLACED_WITHIN_REAL_S
        )
        if not ok:
            problems.append(f"first {first.contact_id} not cancelled: {body!r}")
        ok, body = ex.wait_contact(
            second.contact_id,
            lambda x: (
                ex.state_of(x) == "scheduled"
                and (x or {}).get("contact_execution_id") not in (None, rejected_ce)
            ),
            REPLACED_WITHIN_REAL_S,
        )
        if not ok:
            problems.append(
                f"second {second.contact_id} not replaced by a new scheduled execution within "
                f"5 s: {body!r} (rejected one {rejected_ce})"
            )
        new_ce = None if body is None else body.get("contact_execution_id")
        ex.run_past(second)
        if len(seen.of(names.CONTACT_REJECT)) != 1:
            problems.append(
                f"{len(seen.of(names.CONTACT_REJECT))} contact.reject in all, expected only the "
                "first one"
            )
        if len(seen.alerts("contact-rejected")) != alerts_before:
            problems.append("a new contact-rejected alert after the first contact left")
        ce_id, p = ex.lifecycle_problems(seen, second)
        problems += [x for x in p if "rejected" not in x]  # the first reject is expected
        if ce_id is not None and ce_id != new_ce:
            problems.append(f"second ran as {ce_id}, expected the new execution {new_ce}")
        problems += ex.grade_problems(seen, second, "pass", {"gnd": "pass"})
        if seen.of(names.CONTACT_START, contact_id=first.contact_id):
            problems.append("the first contact, left out, was started")
    assert not problems, "\n".join(problems)
