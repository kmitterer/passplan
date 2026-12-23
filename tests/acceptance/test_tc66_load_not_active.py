"""TC-66 (REQ-011): an `spc-load` passes; then `set-telemetry` sets the spacecraft's
`schedule_version` back to the older value. One `load-at-risk` alert; the spacecraft page
shows the load uploaded but not active; the contact's grade is unchanged (design.md §4.5,
BD-107, D-38).

Real spacecraft, contact, `nominal` template, `spc-load` procedure, command-control, ground
and spacecraft (support/passes.py): the next `nominal` contact of a spacecraft whose
transmitter is off. **Stand-in:** the `mission-planning.activity.add` that puts the
`spc-load` on that spacecraft's list (support/standins.py), with a load file of the test's
own (`data/loads/zz-test-…`) at the spacecraft's current `schedule_version` + 1, as TC-18.

- the `spc-load` completes pass in the contact; `GET /v1/spacecraft` then shows
  `uploaded_load` {schedule_version (new), load_date, activity_id, uploaded_at};
- at least 3 s (simulated) after the passing `task.finish` (past the 2 s tolerance, so the
  first report with the older value counts), `set-telemetry` sets `schedule_version` to the
  older value; within 2 s (simulated) of the first state report sampled after that with the
  older value, one `alert.raise` `load-at-risk` (critical), refs `activity_id`,
  `schedule_version` (uploaded) and `reported_schedule_version`, message
  `load <new> uploaded but spacecraft reports <old>`;
- no second `load-at-risk` for that load, though later reports still show the older value
  (the test checks that at least two more came);
- `GET /v1/spacecraft`: `schedule_version` the older one, `uploaded_load.schedule_version`
  the new one; the UI's `/spacecraft/{scid}`: data-load-state `not-active`, the uploaded and
  the active version as separate values;
- the contact is graded as its tasks say: every task passed, so `pass` (the alert changes no
  grade).

The vehicle is left at its original `schedule_version` (the older value). The refs' values
are compared as text, as the spec doesn't give their JSON type. About 5 to 15 min real
(the next contact at 10x), so `slow`.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import admin, config, content, kafka, names, passes, rf, simtime, standins, ui
from support import executive as ex
from support import operator as op

pytestmark = [pytest.mark.tc("TC-66"), pytest.mark.req("REQ-011"), pytest.mark.slow]

CODE = "load-at-risk"
TOLERANCE_S = 2.0  # simulated: the alert within this of the first report (TC-66)
SET_AFTER_S = 3.0  # simulated: past the 2 s tolerance after the pass (design.md §4.5)
ADVANCE_REAL_S = 10 * 3600 / config.MAX_TEST_SPEED  # up to 10 h (simulated) to the contact
LOAD_DONE_REAL_S = 120.0  # a bound on waiting for the spc-load to pass, after contact.start
SHOWN_WITHIN_REAL_S = 10.0


def _alerts(seen: ex.Seen, activity_id: str) -> list[kafka.Record]:
    return [a for a in seen.alerts(CODE) if str(ex.refs(a).get("activity_id")) == activity_id]


def test_tc66_uploaded_load_not_active_raises_one_load_at_risk(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    load_files: rf.LoadFiles,
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    c = passes.pick_nominal(simtime.now())
    scid = c.scid
    passes.storage_ok(c, report, "TC-66")
    old = int(rf.vehicle(scid).get("schedule_version") or 0)
    new = old + 1
    load_date = (c.aos + timedelta(days=1)).date().isoformat()
    path = load_files.write(f"{scid}-{load_date}.json", rf.load_file(scid, load_date, new, [c]))
    activity_id = content.new_id("spc-load")
    args = {"loadfile": path, "load_date": load_date, "schedule_version": new}
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as ltap:
        standins.mp_add(scid, activity_id, "spc-load", args)
        list_cleanup.append((scid, activity_id))
        assert ltap.first(lambda r: r.key == scid and activity_id in admin.ids(r.data), 10.0), (
            f"spc-load {activity_id} not listed for {scid}"
        )
    time.sleep(ex.SETTLE_REAL_S)
    problems: list[str] = []
    simtime.advance_to(
        ex.start_at(c) - timedelta(seconds=40), then_speed=10, max_real_s=ADVANCE_REAL_S
    )
    with kafka.Tap(*passes.TOPICS, names.STATE_TOPIC, names.CONTACT_REQUEST_TOPIC) as tap:
        seen = ex.Seen(tap, scid)
        lead = (c.los - simtime.now()).total_seconds()
        done = seen.wait(
            names.TASK_COMPLETE, simtime.real_s(max(lead, 0), 10) + 10, activity_id=activity_id
        )
        assert done, f"the spc-load {activity_id} didn't complete in the contact"
        assert done[0].data.get("result") == "pass", (
            f"setup: the spc-load completed {done[0].data.get('result')!r} "
            f"({done[0].data.get('reason')!r}); TC-66 needs a pass"
        )
        exes = seen.of(names.TASK_EXECUTE, activity_id=activity_id)
        exe_id = str(exes[-1].data.get("execution_id")) if exes else ""
        finishes = seen.of(names.TASK_FINISH, execution_id=exe_id)
        assert finishes, "no command-control task.finish for the spc-load"
        uploaded_at = ex.at(finishes[-1])
        up = op.uploaded_load(scid)
        if up is None:
            problems.append(f"after the pass: no {op.UPLOADED_LOAD} in GET /v1/spacecraft")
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
                if abs((at - uploaded_at).total_seconds()) > TOLERANCE_S:
                    problems.append(
                        f"uploaded_at {simtime.fmt(at)}, the task.finish at "
                        f"{simtime.fmt(uploaded_at)}"
                    )
        if _alerts(seen, activity_id):
            problems.append("load-at-risk raised before the version went back")
        ex.run_until(uploaded_at + timedelta(seconds=SET_AFTER_S))
        set_at = simtime.now()
        rf.set_telemetry(scid, {"schedule_version": old})

        def older(r: kafka.Record) -> bool:
            return (
                r.key == scid
                and r.type == names.STATE_REPORT
                and r.data.get("schedule_version") == old
                and simtime.parse(str(r.data.get("sampled_at"))) >= set_at
            )

        first = tap.first(older, simtime.real_s(10, 10) + 5)
        assert first is not None, f"no state report with schedule_version {old} after the set"
        first_at = simtime.parse(str(first.data.get("sampled_at")))
        deadline = time.monotonic() + simtime.real_s(10, 10) + 5
        while not _alerts(seen, activity_id) and time.monotonic() < deadline:
            time.sleep(0.05)
        alerts = _alerts(seen, activity_id)
        if not alerts:
            problems.append(f"no {CODE} alert naming {activity_id}")
        else:
            a = alerts[0]
            problems += ex.near(a, first_at, f"{CODE} (after the first older report)", TOLERANCE_S)
            if ex.at(a) < first_at - timedelta(seconds=TOLERANCE_S):
                problems.append(f"{CODE} came before the first report with the older value")
            refs = ex.refs(a)
            for k, v in (
                ("schedule_version", new),
                ("reported_schedule_version", old),
            ):
                if str(refs.get(k)) != str(v):
                    problems.append(f"{CODE} refs.{k} {refs.get(k)!r}, expected {v}")
            if a.data.get("severity") != "critical":
                problems.append(f"{CODE} severity {a.data.get('severity')!r}, expected critical")
            msg = f"load {new} uploaded but spacecraft reports {old}"
            if a.data.get("message") != msg:
                problems.append(f"{CODE} message {a.data.get('message')!r}, expected {msg!r}")
        asked = [
            r
            for r in seen.of(names.CONTACT_REQUEST)
            if ex.at(r) >= set_at and activity_id in str(r.data)
        ]
        if asked:
            problems.append("a contact.request was sent for the load that was uploaded (§4.5)")
        passes.run_through(c)
        later = [r for r in tap.records(older) if r.offset > first.offset]
        if len(later) < 2:
            problems.append(
                f"setup: only {len(later)} later reports with the older value, so 'no second "
                "alert' isn't shown"
            )
        if len(_alerts(seen, activity_id)) > 1:
            problems.append(f"{len(_alerts(seen, activity_id))} {CODE} alerts, expected one")
        _, p = ex.lifecycle_problems(seen, c)
        problems += p
        task_results = {
            str(r.data.get("activity_id")): r.data.get("result")
            for r in seen.of(names.TASK_COMPLETE, contact_id=c.contact_id)
        }
        failed = {k: v for k, v in task_results.items() if v != "pass"}
        done_c = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if failed:
            problems.append(f"setup: tasks didn't all pass ({failed}), so the grade isn't judged")
        elif len(done_c) == 1 and done_c[0].data.get("result") != "pass":
            problems.append(
                f"graded {done_c[0].data.get('result')!r} though every task passed: the alert "
                "changed the grade"
            )
    deadline = time.monotonic() + SHOWN_WITHIN_REAL_S
    while True:
        s = op.spacecraft(scid) or {}
        up = op.uploaded_load(scid) or {}
        el = ui.page(ui.spacecraft(scid)).by_id(ui.id_spacecraft(scid))
        shown_ok = (
            s.get("schedule_version") == old
            and str(up.get("schedule_version")) == str(new)
            and el is not None
            and el.get(ui.A_LOAD_STATE) == ui.LOAD_NOT_ACTIVE
        )
        if shown_ok or time.monotonic() > deadline:
            break
        time.sleep(0.5)
    if s.get("schedule_version") != old:
        problems.append(f"GET /v1/spacecraft: schedule_version {s.get('schedule_version')!r}")
    if str(up.get("schedule_version")) != str(new):
        problems.append(f"GET /v1/spacecraft: {op.UPLOADED_LOAD} {up!r}, expected version {new}")
    problems += ui.attrs_problems(
        el,
        f"UI {ui.spacecraft(scid)}",
        {
            ui.A_LOAD_STATE: ui.LOAD_NOT_ACTIVE,
            ui.A_UPLOADED_VERSION: new,
            ui.A_SCHEDULE_VERSION: old,
        },
    )
    report.append(f"TC-66: {scid} load {new} uploaded, set back to {old} (left there)")
    assert not problems, f"{scid}:\n" + "\n".join(problems)
