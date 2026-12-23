"""TC-02 (REQ-003, REQ-060): a new schedule moves one contact, leaves one out, adds one, and
changes one that is active. Moved: updated in place. Left out: cancelled, with no event
published. Added: created. Active: finishes as it started.

**Stand-in:** snapshots for a spacecraft of the tests' own (support/rf.py), with a template
of the tests' own (support/executive.py): `gep-check` at AOS - 30 s, a spacecraft task at
AOS + 10 s, one at LOS - 30 s, `archive-telemetry` at LOS.

1. Version 1: A (starts at once), B and C later.
2. Once A's `contact.start` is out, version 2: A with AOS 20 s later and LOS 60 s later, B
   moved 10 min later, C left out, D added.
3. Within 5 s (real; the bound passplan-executive's other changes have, REQ-007), B shows
   the new times with the same `contact_execution_id` (updated in place); C is no longer
   upcoming and still readable as `cancelled`, `reason` `schedule-replaced`, with a
   `cancelled_at` between the two snapshots (REQ-060's time and reason without an event,
   design.md §4.8); D is `scheduled`.
4. A runs to its end: its LOS-phase tasks at the old LOS - 30 s and LOS, `contact.stop` at
   the old LOS + 2 min, graded pass.
5. No event of passplan-executive's ever names C (REQ-060, BD-82).

Changed 2026-12-22 (BD-105, D-39): a third schedule has the left-out contact again. A new
`scheduled` contact execution, with a new `contact_execution_id`, replaces the cancelled one,
and it runs. Checked in a test of its own, with a stand-in spacecraft of its own, so the
contact that comes back is soon (in the first test C comes back over D's times):
1. version 1: Q (AOS 10 min ahead) and P (an hour later); Q is `scheduled`;
2. version 2: P only; Q `cancelled`, `schedule-replaced`;
3. version 3: P and Q again, Q unchanged; within 5 s (real) `GET /v1/contacts/{Q}` shows
   `scheduled` with a `contact_execution_id` other than the cancelled one's;
4. Q runs: `contact.start` and `contact.stop` at their times, once each, naming the new
   `contact_execution_id`; graded pass; nothing published for the cancellation or the
   replacement (no `contact.reject`, no alert about Q).
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime

pytestmark = [pytest.mark.tc("TC-02"), pytest.mark.req("REQ-003", "REQ-060")]

APPLIED_WITHIN_REAL_S = 5.0
TOL = timedelta(seconds=ex.TOL_S)


def test_tc02_new_schedule_moves_cancels_adds_and_spares_the_active_contact(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc02",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("sc-first", ex_procs["sc"], "aos", 10),
            ex.Act("sc-last", ex_procs["sc"], "los", -30),
            ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
        ],
    )
    s = rf.StandIn("tc02")
    standins.append(s)
    now = simtime.now()
    a = s.contact(
        now + timedelta(seconds=140), now + timedelta(seconds=380), contact_type=t.contact_type
    )
    b = s.contact(
        a.los + timedelta(minutes=30), a.los + timedelta(minutes=34), contact_type=t.contact_type
    )
    c = s.contact(
        b.los + timedelta(minutes=30), b.los + timedelta(minutes=34), contact_type=t.contact_type
    )
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        v1_at = simtime.now()
        s.publish([a, b, c])
        assert seen.wait(names.CONTACT_START, simtime.real_s(60), contact_id=a.contact_id), (
            f"no contact.start for {a.contact_id}"
        )
        ok, before_b = ex.wait_contact(b.contact_id, lambda x: ex.state_of(x) == "scheduled", 5)
        assert ok, f"{b.contact_id} not scheduled: {before_b!r}"
        assert before_b is not None

        a2 = rf.Contact(
            a.scid,
            a.contact_id,
            a.antenna,
            a.aos + timedelta(seconds=20),
            a.los + timedelta(seconds=60),
            a.contact_type,
        )
        b2 = rf.Contact(
            b.scid,
            b.contact_id,
            b.antenna,
            b.aos + timedelta(minutes=10),
            b.los + timedelta(minutes=10),
            b.contact_type,
        )
        d = s.contact(c.aos, c.los, contact_type=t.contact_type)
        s.publish([a2, b2, d])

        def moved(x: dict | None) -> bool:
            return (
                x is not None
                and x.get("state") == "scheduled"
                and simtime.parse(str(x.get("aos"))) == b2.aos
                and simtime.parse(str(x.get("los"))) == b2.los
            )

        ok, after_b = ex.wait_contact(b.contact_id, moved, APPLIED_WITHIN_REAL_S)
        if not ok:
            problems.append(f"B {b.contact_id} not moved within 5 s: {after_b!r}")
        elif after_b is not None and after_b.get("contact_execution_id") != before_b.get(
            "contact_execution_id"
        ):
            problems.append("B: contact_execution_id changed: not updated in place")
        ok, body_d = ex.wait_contact(d.contact_id, lambda x: ex.state_of(x) == "scheduled", 5)
        if not ok:
            problems.append(f"D {d.contact_id} not created as scheduled: {body_d!r}")
        deadline = time.monotonic() + APPLIED_WITHIN_REAL_S
        while True:
            upcoming = {x.get("contact_id") for x in ex.contacts("upcoming", s.scid)}
            body_c = ex.contact(c.contact_id)
            gone = c.contact_id not in upcoming and ex.state_of(body_c) == "cancelled"
            if gone or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        if not gone:
            problems.append(
                f"C {c.contact_id} not cancelled within 5 s: upcoming {c.contact_id in upcoming}, "
                f"GET {body_c!r}"
            )
        elif body_c is not None:
            if body_c.get("reason") != "schedule-replaced":
                problems.append(f"C: reason {body_c.get('reason')!r}, expected 'schedule-replaced'")
            try:
                when = simtime.parse(str(body_c.get("cancelled_at")))
            except ValueError:
                problems.append(f"C: cancelled_at {body_c.get('cancelled_at')!r} is not a time")
            else:
                if not v1_at - TOL <= when <= simtime.now() + TOL:
                    problems.append(f"C: cancelled_at {simtime.fmt(when)} not after version 1")

        ex.run_until(ex.stop_at(a) + timedelta(seconds=10))
        time.sleep(1.0)
        ce_id, p = ex.lifecycle_problems(seen, a)  # the times of version 1
        problems += [f"A: {x}" for x in p]
        if ce_id:
            for act in t.acts:
                run, p = ex.task_run(seen, ce_id, act.activity_id)
                problems += [f"A: {x}" for x in p]
                if run is not None and act.ref == "los":
                    problems += ex.near(run.execute, act.at(a), f"A: {act.activity_id} started")
        problems += ex.grade_problems(seen, a, "pass", {x.activity_id: "pass" for x in t.acts})
        about_c = tap.records(
            lambda r: (
                r.key == s.scid
                and (
                    r.data.get("contact_id") == c.contact_id
                    or (r.data.get("refs") or {}).get("contact_id") == c.contact_id
                )
            )
        )
        if about_c:
            problems.append(f"C: events published: {[r.describe() for r in about_c]}")
    assert not problems, "\n".join(problems)


def test_tc02_a_contact_that_comes_back_gets_a_new_execution_and_runs(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc02back",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("sc-first", ex_procs["sc"], "aos", 10),
        ],
    )
    s = rf.StandIn("tc02back")
    standins.append(s)
    now = simtime.now()
    q = s.contact(
        now + timedelta(minutes=10), now + timedelta(minutes=14), contact_type=t.contact_type
    )
    later = q.los + timedelta(hours=1)
    p_ = s.contact(later, later + timedelta(minutes=4), contact_type=t.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([q, p_])
        ok, first = ex.wait_contact(q.contact_id, lambda x: ex.state_of(x) == "scheduled", 5)
        assert ok and first is not None, f"{q.contact_id} not scheduled: {first!r}"
        old_ce = first.get("contact_execution_id")
        s.publish([p_])
        ok, gone = ex.wait_contact(
            q.contact_id, lambda x: ex.state_of(x) == "cancelled", APPLIED_WITHIN_REAL_S
        )
        assert ok, f"{q.contact_id} not cancelled by version 2: {gone!r}"
        s.publish([q, p_])
        ok, back = ex.wait_contact(
            q.contact_id,
            lambda x: (
                ex.state_of(x) == "scheduled" and (x or {}).get("contact_execution_id") != old_ce
            ),
            APPLIED_WITHIN_REAL_S,
        )
        if not ok:
            problems.append(
                f"version 3: {q.contact_id} not replaced by a new scheduled execution within "
                f"5 s: {back!r} (cancelled one {old_ce})"
            )
        new_ce = None if back is None else back.get("contact_execution_id")
        ex.run_past(q)
        ce_id, p = ex.lifecycle_problems(seen, q)
        problems += p
        if ce_id is not None and ce_id != new_ce:
            problems.append(f"Q ran as {ce_id}, expected the new execution {new_ce}")
        if ce_id == old_ce:
            problems.append("Q ran as the cancelled contact execution")
        problems += ex.grade_problems(
            seen, q, "pass", {"gep-check": "pass", "sc-first": "pass"}
        )
        about_q = [
            r.describe()
            for r in seen.of(names.CONTACT_REJECT, names.ALERT_RAISE)
            if r.data.get("contact_id") == q.contact_id
            or (r.data.get("refs") or {}).get("contact_id") == q.contact_id
        ]
        if about_q:
            problems.append(f"Q: published for the cancel or the replacement: {about_q}")
    assert not problems, "\n".join(problems)
