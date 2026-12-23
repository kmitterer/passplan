"""TC-18 (REQ-011): the daily `spc-load` runs, once failing and once passing. The load is
active only after the pass; the UI shows the new `schedule_version`.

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
  listed; passplan-executive's `GET /v1/spacecraft` and the UI's `/spacecraft/{scid}`
  (data-schedule-version) don't show the new version;
- second contact: one `task.execute`, completing pass; one `activity.complete`; it leaves the
  list; spacecraft telemetry, `GET /v1/spacecraft` and the UI show the new version.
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


def test_tc18_spc_load_active_only_after_it_passes(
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
        if len(seen.of(names.ACTIVITY_COMPLETE, activity_id=activity_id)) != 1:
            problems.append("contact 2: not one activity.complete for the spc-load")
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
    report.append(f"TC-18: {scid} schedule_version {old} -> {new} (test load)")
    assert not problems, f"{scid}:\n" + "\n".join(problems)
