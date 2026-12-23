"""TC-20 (REQ-012, REQ-045): an `spc-load` is listed and no contact is left before its day
starts. One alert and one contact request, with SCID, reason and time window.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py) whose only
contact is 10 min after the next 00:00:00Z, and Mission Planning's `activity.add` of an
`spc-load` for it (support/standins.py), added now. The load covers the first UTC day that
starts after it was added (BD-38), so its deadline is that 00:00:00Z and no contact is left
before it. If the next midnight is less than 15 min (simulated) ahead, the test first runs
the clock past it, so the deadline doesn't pass during the test.

Within 10 s (real) of the add [assumed bound: the spec gives none]:
- one `passplan.alert.raise` with code `load-at-risk`, severity `critical`, the SCID and a
  message (design.md §4.5);
- one `passplan.contact.request` on `passplan.contact-request.v1` (key SCID, source
  passplan-executive) with the SCID, a reason, `window_start` no later than the request and
  no earlier than the add, and `window_end` the load's 00:00:00Z (REQ-045, event-catalog.md
  §2.4).
Then the schedule is published again, unchanged but for its version: still one of each.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from support import content, kafka, names, rf, simtime
from support import executive as ex
from support import standins as mp

pytestmark = [pytest.mark.tc("TC-20"), pytest.mark.req("REQ-012", "REQ-045")]

WITHIN_REAL_S = 10.0  # [assumed]
NEAR_MIDNIGHT_S = 900.0


def _next_midnight(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)


def test_tc20_load_at_risk_raises_one_alert_and_one_contact_request(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates, "tc20", [ex.Act("gep", ex_procs["gnd"], "aos", -30, {"sleep_s": 5})]
    )
    deadline = _next_midnight(simtime.now())
    if (deadline - simtime.now()).total_seconds() < NEAR_MIDNIGHT_S:
        simtime.advance_to(deadline + timedelta(seconds=60), then_speed=10)
        deadline = _next_midnight(simtime.now())
    s = rf.StandIn("tc20")
    standins.append(s)
    aos = deadline + timedelta(minutes=10)
    c = s.contact(aos, aos + timedelta(seconds=300), contact_type=t.contact_type)
    s.publish([c])
    time.sleep(ex.SETTLE_REAL_S)
    load = content.new_id("spc-load")
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CONTACT_REQUEST_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        added = simtime.now()
        mp.mp_add(
            s.scid,
            load,
            "spc-load",
            {
                "loadfile": f"/data/loads/{s.scid}.json",
                "load_date": deadline.date().isoformat(),
                "schedule_version": 1,
            },
        )
        list_cleanup.append((s.scid, load))
        alerts = _wait(lambda: seen.alerts("load-at-risk"))
        requests = _wait(lambda: seen.of(names.CONTACT_REQUEST))
        problems += _alert_problems(alerts, s.scid)
        problems += _request_problems(requests, s.scid, added, deadline)

        s.publish([c])  # again: nothing new is at risk
        time.sleep(ex.SETTLE_REAL_S + 3)
        if len(seen.alerts("load-at-risk")) != 1:
            problems.append(
                f"after the schedule again: {len(seen.alerts('load-at-risk'))} load-at-risk"
            )
        if len(seen.of(names.CONTACT_REQUEST)) != 1:
            problems.append(
                f"after the schedule again: {len(seen.of(names.CONTACT_REQUEST))} contact.request"
            )
    assert not problems, "\n".join(problems)


def _wait(get) -> list[kafka.Record]:
    end = time.monotonic() + WITHIN_REAL_S
    while True:
        found = get()
        if found or time.monotonic() > end:
            time.sleep(1.0)  # a duplicate would come right after
            return get()
        time.sleep(0.1)


def _alert_problems(alerts: list[kafka.Record], scid: str) -> list[str]:
    if len(alerts) != 1:
        return [f"{len(alerts)} load-at-risk alerts within {WITHIN_REAL_S:.0f} s, expected one"]
    a = alerts[0]
    p = kafka.envelope_problems(a, type_=names.ALERT_RAISE, source=ex.APP, key=scid, subject=scid)
    d = a.data
    if d.get("severity") != "critical":
        p.append(f"load-at-risk severity {d.get('severity')!r}, expected critical")
    if d.get("scid") != scid:
        p.append(f"load-at-risk scid {d.get('scid')!r}")
    if not isinstance(d.get("message"), str) or not d.get("message"):
        p.append("load-at-risk without a message")
    return p


def _request_problems(
    requests: list[kafka.Record], scid: str, added: datetime, deadline: datetime
) -> list[str]:
    if len(requests) != 1:
        return [f"{len(requests)} contact.request within {WITHIN_REAL_S:.0f} s, expected one"]
    r = requests[0]
    p = kafka.envelope_problems(
        r, type_=names.CONTACT_REQUEST, source=ex.APP, key=scid, subject=scid
    )
    if r.topic != names.CONTACT_REQUEST_TOPIC:
        p.append(f"contact.request on {r.topic}")
    d = r.data
    if d.get("scid") != scid:
        p.append(f"contact.request scid {d.get('scid')!r}")
    if not isinstance(d.get("reason"), str) or not d.get("reason"):
        p.append("contact.request without a reason")
    try:
        start = simtime.parse(str(d.get("window_start")))
        end = simtime.parse(str(d.get("window_end")))
    except ValueError:
        return [*p, f"contact.request window {d.get('window_start')!r} to {d.get('window_end')!r}"]
    tol = timedelta(seconds=ex.TOL_S)
    if not (added - tol <= start <= ex.at(r) + tol):
        p.append(
            f"window_start {simtime.fmt(start)} not between the add {simtime.fmt(added)} "
            f"and the request {simtime.fmt(ex.at(r))}"
        )
    if end != deadline:
        p.append(f"window_end {simtime.fmt(end)}, expected the load's day {simtime.fmt(deadline)}")
    return p
