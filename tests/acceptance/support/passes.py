"""Real contacts for the increment 6 tests that need the whole chain (TC-18, TC-23, TC-31,
TC-32): Mission Planning's schedule, the `nominal` template, command-control, ground and
spacecraft, as TC-11 uses them (test_tc11_nominal_contact.py).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from support import admin, names, rf, simtime
from support import executive as ex

LEAD_S = 200.0  # the contact's AOS at least this far ahead when a test picks it
# simulated: no other contact of the spacecraft until this long after the watched contact's
# `contact.stop`; passplan-executive runs that next contact too, and its `tx-on` would bring
# frames and leave the transmitter on before the checks end (as TC-11)
NEXT_GAP_S = 180.0
STORAGE_LIMIT = 95  # §6.2: health-check's `storage_used_pct < 95`
TOPICS = (*ex.TOPICS, names.CC_TASK_TOPIC, names.CONTACT_STATUS_TOPIC, names.DYNAMIC_LIST_TOPIC)


def _quiet_before(c: rf.Contact, contacts: list[rf.Contact], now: datetime) -> bool:
    """No other contact of the spacecraft before `c` that hasn't stopped yet."""
    return not any(o.scid == c.scid and o.aos < c.aos and ex.stop_at(o) > now for o in contacts)


def _quiet_after(c: rf.Contact, contacts: list[rf.Contact]) -> bool:
    """No other contact of the spacecraft starting until NEXT_GAP_S after `c`'s stop."""
    end = ex.stop_at(c) + timedelta(seconds=NEXT_GAP_S)
    return not any(o.scid == c.scid and c.aos < o.aos < end for o in contacts)


def pick_nominal(now: datetime, lead_s: float = LEAD_S) -> rf.Contact:
    """The next `nominal` contact, AOS at least `lead_s` ahead, of a spacecraft whose
    transmitter is off, with no other contact of it before or running and none starting until
    NEXT_GAP_S after its stop; one whose list is empty if there is one among the next twelve
    (as TC-11)."""
    off = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    contacts = rf.real_contacts()
    found = [
        c
        for c in contacts
        if c.contact_type == "nominal"
        and c.scid in off
        and c.aos >= now + timedelta(seconds=lead_s)
        and _quiet_before(c, contacts, now)
        and _quiet_after(c, contacts)
    ][:12]
    assert found, "no nominal contact ahead in Mission Planning's latest schedules"
    for c in found:
        if not ex.listed(c.scid):
            return c
    return found[0]


def pick_pair(now: datetime, lead_s: float = LEAD_S) -> tuple[rf.Contact, rf.Contact]:
    """Two consecutive `nominal` contacts of one spacecraft (nothing of it between them),
    the first picked as `pick_nominal` picks one; each with NEXT_GAP_S of nothing after it."""
    off = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    contacts = rf.real_contacts()
    pairs: list[tuple[rf.Contact, rf.Contact]] = []
    for c in contacts:
        if not (
            c.contact_type == "nominal"
            and c.scid in off
            and c.aos >= now + timedelta(seconds=lead_s)
            and _quiet_before(c, contacts, now)
        ):
            continue
        after = sorted(
            (o for o in contacts if o.scid == c.scid and o.aos > c.aos), key=lambda o: o.aos
        )
        if (
            after
            and after[0].contact_type == "nominal"
            and _quiet_after(c, contacts)
            and _quiet_after(after[0], contacts)
        ):
            pairs.append((c, after[0]))
    assert pairs, "no spacecraft with two consecutive nominal contacts ahead"
    pairs.sort(key=lambda p: p[1].aos)
    for p in pairs[:12]:
        if not ex.listed(p[0].scid):
            return p
    return pairs[0]


def storage_ok(c: rf.Contact, report: list[str], tc: str) -> None:
    """Reset storage if health-check (< 95 %) would fail on it, as TC-11 does, and say so."""
    storage = rf.vehicle(c.scid).get("storage_used_pct")
    if isinstance(storage, (int, float)) and storage >= STORAGE_LIMIT - 5:
        rf.set_telemetry(c.scid, {"storage_used_pct": 40})
        report.append(f"{tc}: storage of {c.scid} was {storage:.1f} %, reset to 40")


def run_through(c: rf.Contact, slowest: float = 10.0) -> None:
    """Wait (at the current speed) until 10 s after the contact's `contact.stop`."""
    end = ex.stop_at(c) + timedelta(seconds=10)
    simtime.wait_until(end, simtime.real_s((end - simtime.now()).total_seconds(), slowest))


_scopes: dict[str, str] = {}


def scope_of(procedure_id: str) -> str:
    """A procedure's scope from passplan-administrator's catalog (design.md §5.1)."""
    if procedure_id not in _scopes:
        resp = admin.get(f"/v1/procedures/{procedure_id}")
        assert resp.status_code == 200, f"GET /v1/procedures/{procedure_id}: {resp.status_code}"
        body: dict[str, Any] = resp.json()
        _scopes[procedure_id] = str(body.get("scope"))
    return _scopes[procedure_id]
