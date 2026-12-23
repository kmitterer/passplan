"""Supporting check (not a test case) of design.md §4.5 (BD-101, lead decision D-27): a
template activity's approval deadline is absolute. A deny cancels it at once with
`approval-denied`, and a missing approval cancels it at its earliest start with
`approval-missing`, even while its contact is held. A late or second decision is refused
with 409 `approval-closed`. TC-38 covers the same outcomes without a hold.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py) with two
activities of a hazardous procedure of the tests' own (spacecraft, 10 s): `h-deny` at
AOS + 40 s and `h-none` at AOS + 60 s. The contact (300 s) is published with its AOS 22 min
ahead. The clock runs at 10x throughout (D-34).

- Two `approval.request`s. The Ops Lead denies `h-deny` (200); `GET /v1/contacts/{id}`
  then shows it cancelled, `approval-denied`, before the contact starts; a grant after the
  deny → 409 `approval-closed`. `h-none` is left unanswered.
- The operator holds the contact at AOS + 5 s. At AOS + 75 s, still held, `h-none` shows
  cancelled, `approval-missing`, and an `approval-missing` alert has been raised; a grant
  for it then → 409 `approval-closed`.
- After a resume at AOS + 90 s neither starts; `contact.complete` lists `h-deny` cancelled
  (`approval-denied`) and `h-none` cancelled (`approval-missing`).
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime
from support import operator as op

pytestmark = [
    pytest.mark.spec("design §4.5"),
    pytest.mark.req("REQ-023"),
    pytest.mark.slow,
]  # slow (#49): 22 min simulated before the contact, about 3.5 min real at 10x

AHEAD = timedelta(minutes=22)
LEAD = timedelta(minutes=15)
SETTLE_REAL_S = 5.0  # a bound on polling the contact, not a tolerance


def _activity(contact_id: str, activity_id: str) -> dict[str, Any]:
    body = ex.contact(contact_id) or {}
    for a in body.get("activities") or []:
        if isinstance(a, dict) and a.get("activity_id") == activity_id:
            return a
    return {}


def _cancelled_problems(contact_id: str, activity_id: str, why: str, when: str) -> list[str]:
    """Poll until the contact shows the activity cancelled with `why`."""
    deadline = time.monotonic() + SETTLE_REAL_S
    while True:
        a = _activity(contact_id, activity_id)
        if a.get("result") == "cancelled" and ex.contains(a.get("reason"), why):
            return []
        if time.monotonic() > deadline:
            return [f"{activity_id} {when}: {a}, expected cancelled, {why!r}"]
        time.sleep(0.2)


def test_spec_approval_deadline_cancels_template_activities_while_held(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    simtime.set_speed(10)
    t = ex.add_template(
        ex_templates,
        "apphold",
        [
            ex.Act("h-deny", ex_procs["haz"], "aos", 40, {"sleep_s": 2}),
            ex.Act("h-none", ex_procs["haz"], "aos", 60, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("apphold")
    standins.append(s)
    aos = simtime.now() + AHEAD
    c = s.contact(aos, aos + timedelta(seconds=300), contact_type=t.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        simtime.advance_to(ex.start_at(c) - LEAD - timedelta(seconds=20), then_speed=10)
        reqs = seen.wait(names.APPROVAL_REQUEST, simtime.real_s(40, 10), count=2)
        by_act = {str(r.data.get("activity_id")): str(r.data.get("approval_id")) for r in reqs}
        assert set(by_act) == {"h-deny", "h-none"}, f"approval.requests for {sorted(by_act)}"

        problems += op.ok_problems(op.deny(by_act["h-deny"]), "deny h-deny")
        problems += _cancelled_problems(c.contact_id, "h-deny", "approval-denied", "after the deny")
        problems += op.refused_problems(
            op.grant(by_act["h-deny"]), op.APPROVAL_CLOSED, "grant h-deny after the deny"
        )

        simtime.advance_to(ex.start_at(c) - timedelta(seconds=20), then_speed=10)
        ex.run_until(c.aos + timedelta(seconds=5))
        problems += op.ok_problems(op.hold(c.contact_id), "hold")
        ex.run_until(c.aos + timedelta(seconds=75))
        body = ex.contact(c.contact_id) or {}
        if body.get(op.HELD_FIELD) is not True:
            problems.append(
                f"contact not held at AOS + 75 s: {op.HELD_FIELD}={body.get(op.HELD_FIELD)!r}"
            )
        problems += _cancelled_problems(
            c.contact_id, "h-none", "approval-missing", "past its deadline while held"
        )
        if not seen.alerts("approval-missing"):
            problems.append("no approval-missing alert by AOS + 75 s")
        problems += op.refused_problems(
            op.grant(by_act["h-none"]), op.APPROVAL_CLOSED, "grant h-none after its deadline"
        )
        ex.run_until(c.aos + timedelta(seconds=90))
        problems += op.ok_problems(op.resume(c.contact_id), "resume")
        ex.run_past(c)

        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        assert ce_id, "\n".join(problems)
        for aid in ("h-deny", "h-none"):
            if seen.execute_of(ce_id, aid):
                problems.append(f"{aid}: task.execute published")
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done:
            out = ex.outcomes(done[0])
            for aid, why in (("h-deny", "approval-denied"), ("h-none", "approval-missing")):
                a = out.get(aid, {})
                if a.get("result") != "cancelled" or not ex.contains(a.get("reason"), why):
                    problems.append(f"contact.complete {aid}: {a}, expected cancelled, {why!r}")
    assert not problems, "\n".join(problems)
