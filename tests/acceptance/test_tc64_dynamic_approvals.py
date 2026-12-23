"""TC-64 (REQ-023, REQ-035): a hazardous dynamic activity is listed through three contacts
of its spacecraft. Contact 1: approved, but a constraint is false, so it doesn't run.
Contact 2: denied. Contact 3: approved. Approvals are per contact (BD-101, design.md §4.5).

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py): one
ground activity at AOS (so each contact has a task), window AOS + 60 s to LOS - 60 s. The
dynamic activity `hz` uses a hazardous procedure of the tests' own with the constraint
`battery_soc >= 20` (spacecraft, 10 s); it is the only activity on the list. Telemetry comes
from a `kafka.Ticker`: `battery_soc` 5 until contact 1 has stopped, then 80. Three contacts
of 300 s, the first with its AOS 22 min ahead, then 26 min apart, so each contact's request
time (`contact.start` - 15 min) comes after the previous contact has stopped. The clock runs
at 10x throughout (D-34: never faster).

For each contact: exactly one `approval.request` for `hz` on `passplan.contact.v1`, at its
`contact.start` - 15 min (within 2 s), naming that contact and its contact execution, with a
new `approval_id`, and `deadline` = its `contact.start` (§4.5, §4.9).

- Contact 1: the Ops Lead grants (200); a second decision (deny) → 409 `approval-closed`.
  `hz` gets no `task.execute` (battery 5 fails the constraint) and stays listed.
- Contact 2: a new request (the grant doesn't carry over). Deny → 200; a grant after it →
  409 `approval-closed`. `hz` is not selected; an operator start in the dynamic window →
  409 `approval-missing` (design §4.9, D-30) with no `task.execute`; `hz` stays listed.
- Contact 3: a new request; grant → 200. `hz` is selected at the window start (it is the
  only activity), passes, gets one `activity.complete`, and leaves the list.
- No `approval-missing` alert is raised for this spacecraft at any time (contacts 1 and 3
  were granted; a deny raises none, §4.5).
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from support import admin, kafka, names, rf, simtime
from support import executive as ex
from support import operator as op

pytestmark = [
    pytest.mark.tc("TC-64"),
    pytest.mark.req("REQ-023", "REQ-035"),
    pytest.mark.slow,
]  # slow (#49): three contacts 26 min apart, about 9 min real at 10x

AHEAD = timedelta(minutes=22)  # the first contact's AOS: built before its request time
GAP = timedelta(minutes=26)  # AOS to AOS: each request after the previous contact.stop
LENGTH = timedelta(seconds=300)
LEAD = timedelta(minutes=15)  # the approval lead time (REQ-023)
LOW, HIGH = 5, 80  # battery_soc: fails, then passes `battery_soc >= 20`
FIELDS = ("contact_execution_id", "approval_id", "procedure_id", "deadline")


def _request_problems(
    req: kafka.Record | None, c: rf.Contact, procedure_id: str, what: str
) -> list[str]:
    if req is None:
        return [f"{what}: no approval.request"]
    p = kafka.envelope_problems(
        req, type_=names.APPROVAL_REQUEST, source=ex.APP, key=c.scid, subject=c.scid
    )
    if req.topic != names.CONTACT_TOPIC:
        p.append(f"{what}: approval.request on {req.topic}")
    p += ex.near(req, ex.start_at(c) - LEAD, f"{what}: approval.request (contact.start - 15 min)")
    for f in FIELDS:
        if not req.data.get(f):
            p.append(f"{what}: approval.request without {f}")
    if req.data.get("contact_id") != c.contact_id:
        p.append(f"{what}: approval.request names contact {req.data.get('contact_id')!r}")
    if req.data.get("procedure_id") != procedure_id:
        p.append(f"{what}: approval.request names procedure {req.data.get('procedure_id')!r}")
    deadline = req.data.get("deadline")
    if deadline and simtime.parse(str(deadline)) != ex.start_at(c):
        p.append(f"{what}: deadline {deadline}, expected contact.start {ex.start_at(c)}")
    return p


def _ce_problems(seen: ex.Seen, req: kafka.Record | None, c: rf.Contact, what: str) -> list[str]:
    """The request names the contact execution that then starts."""
    starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
    if req is None or not starts:
        return []
    ce_id = starts[0].data.get("contact_execution_id")
    if req.data.get("contact_execution_id") != ce_id:
        return [
            f"{what}: approval.request for contact execution "
            f"{req.data.get('contact_execution_id')!r}"
        ]
    return []


def _ce_of(seen: ex.Seen, c: rf.Contact) -> str | None:
    starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
    return str(starts[0].data.get("contact_execution_id")) if starts else None


def test_tc64_hazardous_dynamic_activity_is_approved_per_contact(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    simtime.set_speed(10)
    t = ex.add_template(ex_templates, "tc64", [ex.Act("gnd", ex_procs["gnd"], "aos", 0)])
    s = rf.StandIn("tc64")
    standins.append(s)
    hz_proc = ex_procs["hazcon"]
    hz = ex.add_dynamic(s.scid, hz_proc, {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(s.scid, [hz])
    aos = simtime.now() + AHEAD
    cs = [
        s.contact(aos + i * GAP, aos + i * GAP + LENGTH, contact_type=t.contact_type)
        for i in range(3)
    ]
    c1, c2, c3 = cs
    battery = {"soc": LOW}

    def report() -> dict[str, Any]:
        return ex.state_report(s.scid, {"battery_soc": battery["soc"]}, simtime.now())

    problems: list[str] = []
    with (
        kafka.Ticker(names.STATE_TOPIC, s.scid, report),
        kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap,
    ):
        seen = ex.Seen(tap, s.scid)
        s.publish(cs)
        time.sleep(ex.SETTLE_REAL_S)
        if seen.of(names.APPROVAL_REQUEST):
            problems.append("approval requested earlier than contact 1's request time")

        def request_for(c: rf.Contact, n: int) -> kafka.Record | None:
            """Run to just before `c`'s request time, then wait for its request."""
            simtime.advance_to(ex.start_at(c) - LEAD - timedelta(seconds=20), then_speed=10)
            got = seen.wait(
                names.APPROVAL_REQUEST,
                simtime.real_s(40, 10),
                activity_id=hz,
                contact_id=c.contact_id,
            )
            if len(got) != 1:
                problems.append(f"contact {n}: {len(got)} approval.request for hz, expected one")
            req = got[0] if got else None
            problems.extend(_request_problems(req, c, hz_proc, f"contact {n}"))
            return req

        def run_contact(c: rf.Contact) -> None:
            simtime.advance_to(ex.start_at(c) - timedelta(seconds=20), then_speed=10)
            ex.run_past(c)

        # ---- contact 1: granted, but the constraint is false ----
        r1 = request_for(c1, 1)
        if r1 is not None:
            a1 = str(r1.data.get("approval_id"))
            problems += op.ok_problems(op.grant(a1), "contact 1: grant")
            problems += op.refused_problems(
                op.deny(a1), op.APPROVAL_CLOSED, "contact 1: deny after the grant"
            )
        run_contact(c1)
        problems += _ce_problems(seen, r1, c1, "contact 1")
        ce1 = _ce_of(seen, c1)
        if ce1 is None:
            problems.append("contact 1: no contact.start")
        elif seen.execute_of(ce1, hz):
            problems.append("contact 1: hz started although battery_soc 5 fails its constraint")
        if hz not in ex.listed(s.scid):
            problems.append("contact 1: hz no longer listed")
        battery["soc"] = HIGH

        # ---- contact 2: a new request, denied ----
        r2 = request_for(c2, 2)
        if (
            r1 is not None
            and r2 is not None
            and r2.data.get("approval_id") == r1.data.get("approval_id")
        ):
            problems.append("contact 2: the request reuses contact 1's approval_id")
        if r2 is not None:
            a2 = str(r2.data.get("approval_id"))
            problems += op.ok_problems(op.deny(a2), "contact 2: deny")
            problems += op.refused_problems(
                op.grant(a2), op.APPROVAL_CLOSED, "contact 2: grant after the deny"
            )
        simtime.advance_to(ex.start_at(c2) - timedelta(seconds=20), then_speed=10)
        window_start, _ = t.window_of(c2)
        ex.run_until(window_start + timedelta(seconds=30))
        problems += op.refused_problems(
            op.start(c2.contact_id, hz), op.APPROVAL_MISSING, "contact 2: operator start of hz"
        )
        ex.run_past(c2)
        problems += _ce_problems(seen, r2, c2, "contact 2")
        ce2 = _ce_of(seen, c2)
        if ce2 is None:
            problems.append("contact 2: no contact.start")
        elif seen.execute_of(ce2, hz):
            problems.append("contact 2: hz started although its approval was denied")
        if hz not in ex.listed(s.scid):
            problems.append("contact 2: hz no longer listed after the deny")

        # ---- contact 3: a new request, granted; hz runs ----
        r3 = request_for(c3, 3)
        earlier = {str(r.data.get("approval_id")) for r in (r1, r2) if r is not None}
        if r3 is not None and str(r3.data.get("approval_id")) in earlier:
            problems.append("contact 3: the request reuses an earlier approval_id")
        if r3 is not None:
            problems += op.ok_problems(
                op.grant(str(r3.data.get("approval_id"))), "contact 3: grant"
            )
        run_contact(c3)
        problems += _ce_problems(seen, r3, c3, "contact 3")
        ce3 = _ce_of(seen, c3)
        if ce3 is None:
            problems.append("contact 3: no contact.start")
        else:
            run, p = ex.task_run(seen, ce3, hz)
            problems += [f"contact 3: {x}" for x in p]
            if run is not None:
                problems += ex.near(run.execute, t.window_of(c3)[0], "contact 3: hz selected")
                if run.execute.data.get("kind") != "dynamic":
                    problems.append(f"contact 3: hz kind {run.execute.data.get('kind')!r}")
                if run.result != "pass":
                    problems.append(f"contact 3: hz completed {run.result!r}")
            dones = seen.of(names.ACTIVITY_COMPLETE, activity_id=hz)
            if len(dones) != 1:
                problems.append(f"{len(dones)} activity.complete for hz, expected one")
        time.sleep(ex.SETTLE_REAL_S)
        if hz in admin.ids(admin.get_list(s.scid)):
            problems.append("hz still listed after it passed in contact 3")

        total = seen.of(names.APPROVAL_REQUEST, activity_id=hz)
        if len(total) != 3:
            problems.append(
                f"{len(total)} approval.request for hz in all, expected 3 (one per contact)"
            )
        missing = seen.alerts("approval-missing")
        if missing:
            problems.append(f"{len(missing)} approval-missing alerts; every request was decided")
    assert not problems, "\n".join(problems)
