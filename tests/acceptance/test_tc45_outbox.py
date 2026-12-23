"""TC-45 (REQ-061): passplan-executive is killed after saving a change and before publishing
its event. The event is published once it is back; none is lost.

The fault hook of design.md §4.8 makes "after saving, before publishing" happen on purpose:
`POST /v1/faults {"kind": "hold-outbox"}` stops the outbox relay (rows still commit),
`{"kind": "release-outbox"}` starts it again, and any other kind is refused with 422.

**Stand-in:** a snapshot for a spacecraft of the tests' own (support/rf.py), an hour ahead,
whose handling publishes three events at once: contacts P and Q overlap by 60 s (a
`contact.reject` and a `contact-rejected` alert, REQ-009), and R names a contact type with
no template (a `template-missing` alert, REQ-004).

- With the relay held, `GET /v1/contacts/{Q}` and `{R}` show `rejected` (the change is
  saved) while none of the three events is published (3 s real).
- Released (`test_tc45_held_events_are_published_once_released`): each of the three is
  published exactly once.
- Killed and started again (`test_tc45_saved_events_survive_a_kill`, destructive):
  `docker compose kill -s SIGKILL passplan-executive` while held, then `docker compose start`;
  once it is ready, each of the three is published exactly once, with nothing released by
  the test (a restart starts the relay; the hold isn't part of the saved state).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta

import pytest

from support import compose, config, kafka, names, rf, simtime
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-45"), pytest.mark.req("REQ-061")]

HELD_QUIET_REAL_S = 3.0
SAVED_WITHIN_REAL_S = 5.0
PUBLISHED_WITHIN_REAL_S = 10.0
DUPLICATE_WATCH_REAL_S = 3.0


@pytest.fixture
def released(stack_ready: None) -> Iterator[None]:
    """Whatever happens, the relay runs again afterwards (and passplan-executive is up)."""
    try:
        yield
    finally:
        state = compose.ps().get(names.EXECUTIVE)
        if state is None or state.state != "running":
            compose.start(names.EXECUTIVE)
            web.wait_until_ready([names.EXECUTIVE], timeout=config.RECOVERY_S)
        ex.post_fault({"kind": "release-outbox"})


def _snapshot(s: rf.StandIn) -> tuple[rf.Contact, rf.Contact, rf.Contact]:
    aos = simtime.now() + timedelta(hours=1)
    p = s.contact(aos, aos + timedelta(minutes=8), contact_type="nominal")
    q = s.contact(
        p.los - timedelta(seconds=60), p.los + timedelta(minutes=7), contact_type="nominal"
    )
    r_aos = q.los + timedelta(minutes=30)
    r = s.contact(r_aos, r_aos + timedelta(minutes=8))  # rf.NO_TEMPLATE
    return p, q, r


def _expected(seen: ex.Seen, q: rf.Contact, r: rf.Contact) -> dict[str, list[kafka.Record]]:
    return {
        "contact.reject": seen.of(names.CONTACT_REJECT, contact_id=q.contact_id),
        "contact-rejected alert": [
            a for a in seen.alerts("contact-rejected") if q.contact_id in ex.refs(a).values()
        ],
        "template-missing alert": [
            a
            for a in seen.alerts("template-missing")
            if ex.refs(a).get("contact_id") == r.contact_id
        ],
    }


def _hold_and_change(seen: ex.Seen, s: rf.StandIn) -> tuple[rf.Contact, rf.Contact, list[str]]:
    resp = ex.post_fault({"kind": "hold-outbox"})
    assert resp.is_success, f"POST /v1/faults hold-outbox: HTTP {resp.status_code}"
    p, q, r = _snapshot(s)
    s.publish([p, q, r])
    problems: list[str] = []
    for c in (q, r):
        ok, body = ex.wait_contact(
            c.contact_id, lambda b: ex.state_of(b) == "rejected", SAVED_WITHIN_REAL_S
        )
        if not ok:
            problems.append(
                f"held: {c.contact_id} {ex.state_of(body)!r}, expected rejected (saved)"
            )
    time.sleep(HELD_QUIET_REAL_S)
    early = {k: v for k, v in _expected(seen, q, r).items() if v}
    if early:
        problems.append(f"published while the outbox was held: {sorted(early)}")
    return q, r, problems


def _once(seen: ex.Seen, q: rf.Contact, r: rf.Contact, within_s: float) -> list[str]:
    deadline = time.monotonic() + within_s
    while not all(_expected(seen, q, r).values()) and time.monotonic() < deadline:
        time.sleep(0.2)
    time.sleep(DUPLICATE_WATCH_REAL_S)
    return [
        f"{what}: published {len(recs)} times, expected once"
        for what, recs in _expected(seen, q, r).items()
        if len(recs) != 1
    ]


def test_tc45_fault_hook_refuses_an_unknown_kind(stack_ready: None) -> None:
    resp = ex.post_fault({"kind": "zz-test-no-such-fault"})
    assert resp.status_code == 422, f"POST /v1/faults with an unknown kind: HTTP {resp.status_code}"


def test_tc45_held_events_are_published_once_released(
    released: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    s = rf.StandIn("tc45-held")
    standins.append(s)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        q, r, problems = _hold_and_change(seen, s)
        resp = ex.post_fault({"kind": "release-outbox"})
        assert resp.is_success, f"POST /v1/faults release-outbox: HTTP {resp.status_code}"
        problems += _once(seen, q, r, PUBLISHED_WITHIN_REAL_S)
    assert not problems, "\n".join(problems)


@pytest.mark.destructive
def test_tc45_saved_events_survive_a_kill(
    released: None, at_10x: None, standins: list[rf.StandIn]
) -> None:
    s = rf.StandIn("tc45-kill")
    standins.append(s)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        q, r, problems = _hold_and_change(seen, s)
        compose.kill(names.EXECUTIVE, "SIGKILL")
        compose.start(names.EXECUTIVE)
        statuses = web.wait_until_ready([names.EXECUTIVE], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"passplan-executive not ready again: {statuses}"
        problems += _once(seen, q, r, PUBLISHED_WITHIN_REAL_S)
    assert not problems, "\n".join(problems)
