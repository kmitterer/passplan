"""TC-05 (REQ-008): a schedule with 1,000 contacts arrives. All contact executions are built
within 5 s (real).

**Stand-in:** one snapshot of 1,000 `nominal` contacts for a spacecraft of the tests' own
(support/rf.py), 60 s each, 25 s apart, the first 10 min ahead: all within the next 24 h,
whether the horizon of REQ-002 (default 24 h) is the schedule's or passplan-executive's.
The 5 s run from the moment Kafka acknowledges the snapshot until
`GET /v1/contacts?view=upcoming&scid=…` lists all 1,000 as `scheduled` with the times sent;
the HTTP round trips count against passplan-executive, so the measurement is on the safe
side. REQ-008 also says "or rebuild":
a second snapshot moves every contact by 60 s and is timed the same way. An empty snapshot
cancels them afterwards.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import rf, simtime

pytestmark = [pytest.mark.tc("TC-05"), pytest.mark.req("REQ-008")]

COUNT = 1000
WITHIN_REAL_S = 5.0  # TC-05
LENGTH = timedelta(seconds=60)
GAP = timedelta(seconds=25)


def _built_after(s: rf.StandIn, cs: list[rf.Contact], report: list[str], label: str) -> float:
    want = {c.contact_id: (c.aos, c.los) for c in cs}
    s.publish(cs)
    sent = time.monotonic()
    while True:
        got = ex.contacts("upcoming", s.scid)
        ok = len(got) == COUNT and all(
            x.get("state") == "scheduled"
            and want.get(str(x.get("contact_id")))
            == (simtime.parse(str(x.get("aos"))), simtime.parse(str(x.get("los"))))
            for x in got
        )
        took = time.monotonic() - sent
        if ok:
            report.append(f"TC-05: {COUNT} contacts {label} in {took:.2f} s (real)")
            return took
        if took > WITHIN_REAL_S * 6:
            raise AssertionError(
                f"{label}: after {took:.0f} s passplan-executive lists {len(got)} upcoming "
                f"contacts for {s.scid}, not the {COUNT} sent"
            )
        time.sleep(0.1)


def test_tc05_1000_contacts_are_built_within_5_s(
    stack_ready: None, at_10x: None, standins: list[rf.StandIn], report: list[str]
) -> None:
    s = rf.StandIn("tc05")
    standins.append(s)
    first = simtime.now() + timedelta(minutes=10)
    cs = [
        s.contact(
            first + i * (LENGTH + GAP), first + i * (LENGTH + GAP) + LENGTH, contact_type="nominal"
        )
        for i in range(COUNT)
    ]
    built = _built_after(s, cs, report, "built")
    moved = [
        rf.Contact(
            c.scid,
            c.contact_id,
            c.antenna,
            c.aos + timedelta(seconds=60),
            c.los + timedelta(seconds=60),
            c.contact_type,
        )
        for c in cs
    ]
    rebuilt = _built_after(s, moved, report, "rebuilt")
    assert built <= WITHIN_REAL_S, f"built in {built:.2f} s (real), expected within 5 s"
    assert rebuilt <= WITHIN_REAL_S, f"rebuilt in {rebuilt:.2f} s (real), expected within 5 s"
