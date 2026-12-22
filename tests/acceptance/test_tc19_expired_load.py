"""TC-19 (REQ-027): an `spc-load` is still listed after its day has ended. It never starts in
automated, manual or held; it is shown as expired; it is not in the forecast.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py); its
telemetry from a `kafka.Ticker` (battery 80 %, fresh), so the `spc-load` constraint
`battery_soc >= 30` holds and only the expiry can refuse it; and Mission Planning's
`activity.add` for the `spc-load` (support/standins.py) with its envelope `time` three days
back. A load covers the first UTC day that starts after it was added (BD-38) and expires
when that day ends (BD-54), so this one expired a day or more ago. Its `added_at` is the
event's time (design.md §5.3); the test checks that first.

The list: [expired `spc-load`, `d2`]. Contact 400 s, window AOS + 60 s to LOS - 60 s.

- before the contact: the forecast (`GET /v1/spacecraft/{scid}/forecast`) leaves the
  `spc-load` out of every contact, and projects `d2`; `/spacecraft/{scid}` marks its row
  data-expired="true" (support/ui.py);
- automated: `d2` runs; the `spc-load` never gets a `task.execute` (a pre-start check, so
  automation goes on to `d2`, BD-54);
- an operator's start is refused with 409 `expired-load` in automated mode, in manual mode
  and while the contact is held (design.md §4.9);
- after the contact it is still listed and still marked expired.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import admin, content, forecast, kafka, names, rf, simtime, ui
from support import executive as ex
from support import operator as op
from support import standins as mp

pytestmark = [pytest.mark.tc("TC-19"), pytest.mark.req("REQ-027")]

DAYS_BACK = 3


def test_tc19_expired_spc_load_never_starts(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates, "tc19", [ex.Act("gep", ex_procs["gnd"], "aos", -30, {"sleep_s": 5})]
    )
    s = rf.StandIn("tc19")
    standins.append(s)
    added = simtime.now() - timedelta(days=DAYS_BACK)
    load = content.new_id("spc-load")
    event = kafka.cloudevent(
        names.MP_ACTIVITY_ADD,
        names.MISSION_PLANNING,
        {
            "scid": s.scid,
            "activity_id": load,
            "procedure_id": "spc-load",
            "arguments": {
                "loadfile": f"/data/loads/{s.scid}.json",
                "load_date": (added + timedelta(days=1)).date().isoformat(),
                "schedule_version": 1,
            },
        },
        simtime.fmt(added),
        subject=s.scid,
    )
    mp.mp_add(s.scid, load, "spc-load", event=event)
    list_cleanup.append((s.scid, load))
    ex.wait_listed(s.scid, [load])
    entry = admin.find(admin.get_list(s.scid), load) or {}
    got_added = simtime.parse(str(entry.get("added_at")))
    assert abs((got_added - added).total_seconds()) <= 1, (
        f"spc-load added_at {entry.get('added_at')}, expected the event's time "
        f"{simtime.fmt(added)} (design.md §5.3); the test can't make an expired load"
    )
    d2 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 5}, list_cleanup)
    ex.wait_listed(s.scid, [load, d2])
    c = ex.soon(s, t, 400)
    problems: list[str] = []

    def report() -> dict:  # fresh telemetry, battery 80 %
        return ex.state_report(s.scid, {"battery_soc": 80}, simtime.now())

    with (
        kafka.Ticker(names.STATE_TOPIC, s.scid, report),
        kafka.Tap(*ex.TOPICS) as tap,
    ):
        seen = ex.Seen(tap, s.scid)
        time.sleep(ex.SETTLE_REAL_S)
        s.publish([c])
        time.sleep(forecast.WITHIN_S)
        resp = forecast.get(s.scid)
        if resp.status_code != 200:
            problems.append(f"GET forecast: HTTP {resp.status_code}")
        else:
            fc = resp.json()
            for fcon in fc.get("contacts") or []:
                for a in fcon.get("activities") or []:
                    if a.get("activity_id") == load:
                        problems.append(
                            f"forecast of {fcon.get('contact_id')} has the expired load"
                        )
            fcon = forecast.contact(fc, c.contact_id)
            act = None if fcon is None else forecast.activity(fcon, d2)
            if act is None or "projected_start" not in act:
                problems.append(f"forecast doesn't project d2 in {c.contact_id}")
        problems += _expired_row(s.scid, load, "before the contact")

        # automated: d2 runs, the load doesn't
        ex.run_until(c.aos + timedelta(seconds=90))
        r = op.start(c.contact_id, load)
        problems += op.refused_problems(r, op.EXPIRED_LOAD, "start in automated mode")
        r = op.set_mode([s.scid], "manual")
        selections.manual.add(s.scid)
        problems += op.ok_problems(r, "switch to manual")
        r = op.start(c.contact_id, load)
        problems += op.refused_problems(r, op.EXPIRED_LOAD, "start in manual mode")
        r = op.set_mode([s.scid], "automated")
        problems += op.ok_problems(r, "switch back to automated")
        r = op.hold(c.contact_id)
        problems += op.ok_problems(r, "hold")
        r = op.start(c.contact_id, load)
        problems += op.refused_problems(r, op.EXPIRED_LOAD, "start while held")
        problems += op.ok_problems(op.resume(c.contact_id), "resume")
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if ce_id:
            run, p = ex.task_run(seen, ce_id, d2)
            problems += p
            if run is not None and run.result != "pass":
                problems.append(f"d2 completed {run.result!r} ({run.reason!r})")
        if any(r.data.get("activity_id") == load for r in seen.executes()):
            problems.append("task.execute published for the expired spc-load")
    if load not in ex.listed(s.scid):
        problems.append("the expired spc-load left the list")
    problems += _expired_row(s.scid, load, "after the contact")
    assert not problems, "\n".join(problems)


def _expired_row(scid: str, activity_id: str, when: str) -> list[str]:
    doc = ui.page(ui.spacecraft(scid))
    return ui.attrs_problems(
        doc.by_id(ui.id_list_activity(activity_id)),
        f"{when}: {ui.spacecraft(scid)} row of the spc-load",
        {ui.A_EXPIRED: ui.TRUE},
    )
