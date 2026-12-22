"""TC-01 (REQ-001, REQ-002): a day's schedule for 12 spacecraft arrives. One `scheduled`
contact execution per contact, with every start time and dynamic window worked out from its
template.

Two ways, both read from passplan-executive's `GET /v1/contacts` (a scheduled contact has no
event of its own, event-catalog.md §2.3; the assumed response shape is in
support/executive.py):

- **Stand-in:** a day's schedule (22 h, a contact every 95 min, alternately `nominal` and
  `blind-acquisition`) for each of 12 spacecraft of the tests' own, published on Mission
  Planning's topic as Mission Planning would (support/rf.py). The contacts start an hour
  ahead, so none becomes active during the test; an empty snapshot cancels them afterwards.
- **The scenario's:** Mission Planning's latest real schedule for each of its 12
  spacecraft. The clock is paused while the views are compared, so no contact changes state
  meanwhile (design.md §3: nothing starts while paused).

The expected times come from the templates as passplan-administrator serves them (design.md
§5.1): each activity at AOS or LOS plus its offset, the dynamic window likewise,
`start_at` = AOS - 2 min and `stop_at` = LOS + 2 min (REQ-036).
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from support import executive as ex
from support import planning, rf, simtime

pytestmark = [pytest.mark.tc("TC-01"), pytest.mark.req("REQ-001", "REQ-002")]

SPACECRAFT = 12
PERIOD = timedelta(minutes=95)  # design.md §6.1: synthetic polar orbits of about 95 min
LENGTH = timedelta(minutes=8)
# A day's contacts, all within 24 h of now (REQ-002: the horizon, default 24 h).
DAY = timedelta(hours=22)
TYPES = ("nominal", "blind-acquisition")  # design.md §6.2
BUILT_WITHIN_REAL_S = 30.0  # TC-01 sets no bound; TC-05 is the timed case
EDGE_S = 10.0  # contacts this close to their start_at may be changing state


def _same_time(got: Any, expected: datetime) -> bool:
    try:
        return abs((simtime.parse(str(got)) - expected).total_seconds()) <= 0.001
    except ValueError:
        return False


def contact_problems(
    summary: dict[str, Any] | None,
    detail: dict[str, Any] | None,
    c: rf.Contact,
    t: ex.Template,
    state: str = "scheduled",
) -> list[str]:
    """The contact execution as REQ-002 says it is built (support/executive.py shapes)."""
    w = c.contact_id
    p: list[str] = []
    for label, body in (("list", summary), ("detail", detail)):
        if body is None:
            p.append(f"{w}: not in the {label}")
            continue
        for k, v in (
            ("scid", c.scid),
            ("contact_id", c.contact_id),
            ("contact_type", c.contact_type),
            ("antenna", c.antenna),
            ("state", state),
        ):
            if body.get(k) != v:
                p.append(f"{w} ({label}): {k} {body.get(k)!r}, expected {v!r}")
        for k, v in (
            ("aos", c.aos),
            ("los", c.los),
            ("start_at", ex.start_at(c)),
            ("stop_at", ex.stop_at(c)),
        ):
            if not _same_time(body.get(k), v):
                p.append(f"{w} ({label}): {k} {body.get(k)!r}, expected {simtime.fmt(v)}")
        if not body.get("contact_execution_id"):
            p.append(f"{w} ({label}): no contact_execution_id")
    if detail is None:
        return p
    start, end = t.window_of(c)
    window = detail.get("dynamic_window") or {}
    if not _same_time(window.get("start"), start) or not _same_time(window.get("end"), end):
        p.append(
            f"{w}: dynamic_window {window!r}, expected {simtime.fmt(start)} to {simtime.fmt(end)}"
        )
    acts = [a for a in detail.get("activities") or [] if a.get("kind") == "template"]
    got_ids = [a.get("activity_id") for a in acts]
    want_ids = [a.activity_id for a in t.acts]
    if got_ids != want_ids:
        p.append(f"{w}: template activities {got_ids}, expected {want_ids} in template order")
    for a in acts:
        want = next((x for x in t.acts if x.activity_id == a.get("activity_id")), None)
        if want is None:
            continue
        if a.get("procedure_id") != want.procedure_id:
            p.append(f"{w}: {want.activity_id} procedure {a.get('procedure_id')!r}")
        if not _same_time(a.get("earliest_start"), want.at(c)):
            p.append(
                f"{w}: {want.activity_id} earliest_start {a.get('earliest_start')!r}, "
                f"expected {simtime.fmt(want.at(c))}"
            )
    return p


def _by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(x.get("contact_id")): x for x in items}


def test_tc01_a_days_schedule_for_12_spacecraft_is_built(
    stack_ready: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    templates = {name: ex.catalog_template(name) for name in TYPES}
    first = simtime.now() + timedelta(hours=1)
    plans: dict[str, list[rf.Contact]] = {}
    for i in range(SPACECRAFT):
        s = rf.StandIn(f"tc01-{i:02d}")
        standins.append(s)
        cs = [
            s.contact(
                first + k * PERIOD + timedelta(minutes=i),
                first + k * PERIOD + timedelta(minutes=i) + LENGTH,
                antenna="SVB-1" if k % 2 == 0 else "FBK-2",
                contact_type=TYPES[(i + k) % 2],
            )
            for k in range(int(DAY / PERIOD))
        ]
        plans[s.scid] = cs
        s.publish(cs)

    problems: list[str] = []
    deadline = time.monotonic() + BUILT_WITHIN_REAL_S
    for scid, cs in plans.items():
        want = {c.contact_id for c in cs}
        while True:
            got = _by_id(ex.contacts("upcoming", scid))
            if set(got) == want or time.monotonic() > deadline:
                break
            time.sleep(0.5)
        if set(got) != want:
            problems.append(
                f"{scid}: upcoming {sorted(got)}, expected the {len(want)} contacts sent "
                f"({sorted(want - set(got))[:3]} missing, {sorted(set(got) - want)[:3]} extra)"
            )
        for c in cs:
            problems += contact_problems(
                got.get(c.contact_id), ex.contact(c.contact_id), c, templates[c.contact_type]
            )
    ids = [
        x.get("contact_execution_id")
        for scid in plans
        for x in ex.contacts("upcoming", scid)
        if x.get("contact_execution_id")
    ]
    if len(ids) != len(set(ids)):
        problems.append("contact_execution_id is not unique")
    assert not problems, "\n".join(problems[:60])


def test_tc01_the_scenarios_schedules_are_built(
    stack_ready: None, restore_clock: tuple[float, bool]
) -> None:
    speed, _ = restore_clock
    simtime.set_speed(speed, paused=True)
    now = simtime.now()
    templates: dict[str, ex.Template] = {}
    problems: list[str] = []
    contacts = rf.real_contacts()
    assert contacts, "Mission Planning has published no schedule"
    for scid in planning.SCIDS:
        mine = [c for c in contacts if c.scid == scid]
        got = _by_id(ex.contacts("upcoming", scid))
        edge = {c.contact_id for c in mine if abs((ex.start_at(c) - now).total_seconds()) <= EDGE_S}
        want = {c.contact_id for c in mine if ex.start_at(c) > now} - edge
        have = set(got) - edge
        if have != want:
            problems.append(
                f"{scid}: upcoming has {sorted(have - want)[:3]} that Mission Planning's latest "
                f"schedule doesn't, and lacks {sorted(want - have)[:3]}"
            )
        for c in mine:
            if c.contact_id not in want:
                continue
            if c.contact_type not in templates:
                templates[c.contact_type] = ex.catalog_template(c.contact_type)
            problems += contact_problems(
                got.get(c.contact_id), ex.contact(c.contact_id), c, templates[c.contact_type]
            )
    assert not problems, "\n".join(problems[:60])
