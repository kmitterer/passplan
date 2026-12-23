"""TC-18 (REQ-011, changed 2026-12-22): the daily `spc-load` runs, once failing and once
passing. After the fail: not uploaded, and the active `schedule_version` is unchanged. After
the pass: uploaded (its `schedule_version` and time), and active once telemetry reports it;
`GET /v1/spacecraft` and the UI's spacecraft page show the uploaded and the active
`schedule_version` as separate values, equal here, and no `load-at-risk` alert is raised
(BD-107, design.md §4.5, §7).

Real spacecraft, contacts, `nominal` template, `spc-load` procedure, command-control, ground
and spacecraft (support/passes.py): two consecutive `nominal` contacts of a spacecraft whose
transmitter is off. **Stand-in:** the `mission-planning.activity.add` that puts the
`spc-load` on that spacecraft's list (support/standins.py), so the test knows the load file
and its `schedule_version`: a load file of the test's own (`data/loads/zz-test-…`, §6.1)
with the spacecraft's current `schedule_version` + 1. A command-control fault fails step 1
(the uplink, so nothing reaches the spacecraft) of that spacecraft's next `spc-load`
(design.md §6.7 `fail-step`).

- first contact: one `task.execute` of the `spc-load` (kind dynamic, with the load file's path
  and the version as arguments, REQ-011), completing fail; no `activity.complete`; it stays
  listed; passplan-executive's `GET /v1/spacecraft` shows the old `schedule_version` and no
  `uploaded_load` for this activity, and the UI's `/spacecraft/{scid}` shows neither the new
  version as active (data-schedule-version) nor as uploaded;
- second contact: one `task.execute`, completing pass; one `activity.complete`; it leaves the
  list; `uploaded_load` {schedule_version (new), load_date, activity_id, uploaded_at within
  2 s of the passing `task.finish`}; spacecraft telemetry, `GET /v1/spacecraft` and the UI
  show the new version as active, the UI the new version as uploaded too, with
  data-load-state `active`;
- no `load-at-risk` alert for a load uploaded but not active (refs with
  `reported_schedule_version`) for the spacecraft during the test.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import admin, config, content, faults, kafka, names, passes, rf, simtime, standins, ui
from support import executive as ex
from support import operator as op

pytestmark = [pytest.mark.tc("TC-18"), pytest.mark.req("REQ-011"), pytest.mark.slow]

SHOWN_WITHIN_REAL_S = 10.0
# up to 10 h (simulated) to the next contact, at 10x (D-34): an hour real at most. Two
# contacts of one spacecraft, an orbit apart: about 12 to 15 min real, so `slow`.
ADVANCE_REAL_S = 10 * 3600 / config.MAX_TEST_SPEED


def _version_shown(scid: str) -> tuple[object, object]:
    """(passplan-executive's GET /v1/spacecraft, the UI's data-schedule-version)."""
    s = op.spacecraft(scid) or {}
    doc = ui.page(ui.spacecraft(scid))
    el = doc.by_id(ui.id_spacecraft(scid))
    return s.get("schedule_version"), None if el is None else el.get(ui.A_SCHEDULE_VERSION)


def _uploaded_shown(scid: str) -> tuple[dict | None, object, object]:
    """(passplan-executive's `uploaded_load`, the UI's uploaded version, data-load-state)."""
    el = ui.page(ui.spacecraft(scid)).by_id(ui.id_spacecraft(scid))
    if el is None:
        return op.uploaded_load(scid), None, None
    return op.uploaded_load(scid), el.get(ui.A_UPLOADED_VERSION), el.get(ui.A_LOAD_STATE)


def _bd107_alerts(seen: ex.Seen) -> list[str]:
    """`load-at-risk` alerts for an uploaded load that isn't active (BD-107): refs carry
    `reported_schedule_version`, or the message says `uploaded but`. (A `load-at-risk` for
    the failed load, REQ-012, may come and isn't counted.)"""
    return [
        str(a.data)
        for a in seen.alerts("load-at-risk")
        if "reported_schedule_version" in ex.refs(a)
        or "uploaded but" in str(a.data.get("message"))
    ]


def test_tc18_spc_load_uploaded_after_the_pass_and_active_from_telemetry(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    fault_injector: faults.Injector,
    load_files: rf.LoadFiles,
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    first, second = passes.pick_pair(simtime.now())
    scid = first.scid
    passes.storage_ok(first, report, "TC-18")
    old = int(rf.vehicle(scid).get("schedule_version") or 0)
    new = old + 1
    load_date = (second.aos + timedelta(days=1)).date().isoformat()
    path = load_files.write(
        f"{scid}-{load_date}.json", rf.load_file(scid, load_date, new, [second])
    )
    activity_id = content.new_id("spc-load")
    args = {"loadfile": path, "load_date": load_date, "schedule_version": new}
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as ltap:
        standins.mp_add(scid, activity_id, "spc-load", args)
        list_cleanup.append((scid, activity_id))
        assert ltap.first(lambda r: r.key == scid and activity_id in admin.ids(r.data), 10.0), (
            f"spc-load {activity_id} not listed for {scid}"
        )
    time.sleep(ex.SETTLE_REAL_S)
    fault_injector.fail_step(scid, "spc-load", 1)
    problems: list[str] = []
    simtime.advance_to(
        ex.start_at(first) - timedelta(seconds=40), then_speed=10, max_real_s=ADVANCE_REAL_S
    )
    with kafka.Tap(*passes.TOPICS, names.STATE_TOPIC) as tap:
        seen = ex.Seen(tap, scid)
        passes.run_through(first)
        ce1, p = ex.lifecycle_problems(seen, first)
        problems += p
        run1, p = ex.task_run(seen, str(ce1), activity_id) if ce1 else (None, ["no contact 1"])
        problems += p
        if run1 is not None:
            exe = run1.execute.data
            if exe.get("procedure_id") != "spc-load" or exe.get("kind") != "dynamic":
                problems.append(f"contact 1: spc-load task.execute {exe}")
            if exe.get("arguments") != args:
                problems.append(f"contact 1: arguments {exe.get('arguments')}, expected {args}")
            if run1.result != "fail":
                problems.append(f"contact 1: spc-load completed {run1.result!r}, expected fail")
        if seen.of(names.ACTIVITY_COMPLETE, activity_id=activity_id):
            problems.append("contact 1: activity.complete for the failed spc-load")
        if activity_id not in ex.listed(scid):
            problems.append("after contact 1: the failed spc-load left the list")
        shown = _version_shown(scid)
        if shown[0] == new or shown[1] == str(new):
            problems.append(f"after the failure: version {new} shown already ({shown})")
        if shown[0] != old:
            problems.append(f"after the failure: active version {shown[0]!r}, expected {old}")
        up, ui_up, _ = _uploaded_shown(scid)
        if up is not None and (
            up.get("activity_id") == activity_id or str(up.get("schedule_version")) == str(new)
        ):
            problems.append(f"after the failure: uploaded already ({up})")
        if ui_up == str(new):
            problems.append(f"after the failure: the UI shows {new} as uploaded")

        simtime.advance_to(
            ex.start_at(second) - timedelta(seconds=40), then_speed=10, max_real_s=ADVANCE_REAL_S
        )
        passes.run_through(second)
        ce2, p = ex.lifecycle_problems(seen, second)
        problems += p
        run2, p = ex.task_run(seen, str(ce2), activity_id) if ce2 else (None, ["no contact 2"])
        problems += p
        if run2 is not None and run2.result != "pass":
            problems.append(
                f"contact 2: spc-load completed {run2.result!r} ({run2.reason!r}), expected pass"
            )
        passed_at = None
        if run2 is not None:
            fin = seen.of(names.TASK_FINISH, execution_id=run2.execute.data.get("execution_id"))
            passed_at = ex.at(fin[-1]) if fin else None
        if len(seen.of(names.ACTIVITY_COMPLETE, activity_id=activity_id)) != 1:
            problems.append("contact 2: not one activity.complete for the spc-load")
        problems += [f"load-at-risk raised: {x}" for x in _bd107_alerts(seen)]
    if activity_id in ex.listed(scid):
        problems.append("after contact 2: the spc-load is still listed")
    deadline = time.monotonic() + SHOWN_WITHIN_REAL_S
    while True:
        tm = rf.vehicle(scid).get("schedule_version")
        shown = _version_shown(scid)
        if (tm == new and shown == (new, str(new))) or time.monotonic() > deadline:
            break
        time.sleep(0.5)
    if tm != new:
        problems.append(f"spacecraft reports schedule_version {tm}, expected {new}")
    if shown[0] != new:
        problems.append(f"GET /v1/spacecraft: schedule_version {shown[0]!r}, expected {new}")
    if shown[1] != str(new):
        problems.append(f"UI {ui.spacecraft(scid)}: {ui.A_SCHEDULE_VERSION}={shown[1]!r}")
    up, ui_up, load_state = _uploaded_shown(scid)
    if up is None:
        problems.append(f"GET /v1/spacecraft: no {op.UPLOADED_LOAD} after the pass")
    else:
        want = {"schedule_version": new, "load_date": load_date, "activity_id": activity_id}
        for k, v in want.items():
            if str(up.get(k)) != str(v):
                problems.append(f"{op.UPLOADED_LOAD}.{k} {up.get(k)!r}, expected {v!r}")
        try:
            at = simtime.parse(str(up.get("uploaded_at")))
        except ValueError:
            problems.append(f"{op.UPLOADED_LOAD}.uploaded_at {up.get('uploaded_at')!r}")
        else:
            if passed_at is not None and abs((at - passed_at).total_seconds()) > ex.TOL_S:
                problems.append(
                    f"uploaded_at {simtime.fmt(at)}, the pass at {simtime.fmt(passed_at)}"
                )
    if ui_up != str(new):
        problems.append(f"UI {ui.spacecraft(scid)}: {ui.A_UPLOADED_VERSION}={ui_up!r}")
    if load_state != ui.LOAD_ACTIVE:
        problems.append(f"UI {ui.spacecraft(scid)}: {ui.A_LOAD_STATE}={load_state!r}")
    report.append(f"TC-18: {scid} schedule_version {old} -> {new} (test load)")
    assert not problems, f"{scid}:\n" + "\n".join(problems)
