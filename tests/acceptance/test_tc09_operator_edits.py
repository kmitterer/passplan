"""TC-09 (REQ-005, REQ-103, REQ-105): an operator adds an activity with arguments at the top,
reorders the list, then removes one of Mission Planning's. The complete list is published
after every edit, with actor, time and reason. `activity.remove` reaches Mission Planning.
Arguments reach command-control unchanged.

Increment 2 has passplan-administrator's part (design.md §13):
- each edit over HTTP (design.md §2.3, §5.3) gets its answer (201 with the new
  `activity_id`, 200, 204), and one `passplan.dynamic-list.update.v1` follows with the whole
  list as it now is, `change` {kind, activity_id}, `changed_by` the `X-Demo-User`, `reason`,
  and the envelope `time` the simulated time of the edit (within test-cases.md §1's 2 s of
  the simulated times read just before and after the request);
- each change is checked against the list with the `list_version` just before it
  (support/lists.py), and `list_version` goes up by one;
- the arguments are unchanged, with their JSON types, in every list after the add;
- the removal publishes `passplan-administrator.activity.remove.v1` on
  `passplan-administrator.activity.v1` (key SCID, its own topic since BD-103)
  with scid, activity_id, procedure_id, actor and reason (design.md §5.2, REQ-105), which is
  the topic Mission Planning reads. That Mission Planning *logs and records* it is not
  observable for an ID it didn't issue (it ignores those, BD-83); the test checks it stays
  ready.

The add is done by an `operator` and the reorder by an `ops-lead`, since both roles may edit.
**Stand-in:** "one of Mission Planning's" is added by the test, publishing
`mission-planning.activity.add.v1` as Mission Planning would (support/standins.py).

No bound is given for publishing a list after an edit; 5 s (real) is used, as for catalog
changes (REQ-007).

"Arguments reach command-control unchanged" needs passplan-executive to start the activity
(increment 4): the last test runs the spacecraft's next contact for it.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta

import pytest

from support import admin, cc, checks, config, content, kafka, lists, names, simtime, standins
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-09"), pytest.mark.req("REQ-005", "REQ-103", "REQ-105")]

SCID = "112"
PUBLISHED_WITHIN_S = 5.0  # real; design.md §5.5: within 2 s of the cause, tests allow 5 s
ARGUMENTS = {"state": "on"}  # set-heater's argument (design.md §6.2)
TOL = timedelta(seconds=simtime.TOLERANCE_SIM_S)


def _time_problems(rec: kafka.Record, before: datetime, after: datetime, what: str) -> list[str]:
    text = (rec.value or {}).get("time")
    try:
        t = simtime.parse(str(text))
    except ValueError:
        return [f"{what}: time {text!r} is not a time"]
    if not (before - TOL <= t <= after + TOL):
        return [
            f"{what}: time {text} is not the simulated time of the edit "
            f"({simtime.fmt(before)} to {simtime.fmt(after)}, ± 2 s)"
        ]
    return []


def _edit_problems(
    history: lists.ListHistory,
    rec: kafka.Record | None,
    *,
    what: str,
    position: int | None,
    user: str,
    reason: str,
    before: datetime,
    after: datetime,
) -> list[str]:
    if rec is None:
        return [f"{what}: no dynamic-list.update within {PUBLISHED_WITHIN_S} s"]
    problems = kafka.envelope_problems(
        rec, type_=names.DYNAMIC_LIST_UPDATE, source=names.ADMINISTRATOR, key=SCID, subject=SCID
    )
    change_problems, _ = history.check_change(rec, position=position)
    problems += [f"{what}: {p}" for p in change_problems]
    if rec.data.get("changed_by") != user:
        problems.append(f"{what}: changed_by {rec.data.get('changed_by')!r}, expected {user!r}")
    if rec.data.get("reason") != reason:
        problems.append(f"{what}: reason {rec.data.get('reason')!r}, expected {reason!r}")
    problems += _time_problems(rec, before, after, what)
    return problems


def test_tc09_operator_edits_publish_the_whole_list_and_activity_remove(
    stack_ready: None, list_cleanup: list[tuple[str, str]], report: list[str]
) -> None:
    mp_id = content.new_id("tc09-mp")
    list_cleanup.append((SCID, mp_id))
    operator, ops_lead = admin.OPERATOR["X-Demo-User"], admin.OPS_LEAD["X-Demo-User"]
    problems: list[str] = []
    baseline = admin.get_list(SCID)
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC, names.ADMIN_ACTIVITY_TOPIC) as tap:
        history = lists.ListHistory(tap, SCID, baseline)
        standins.mp_add(SCID, mp_id, "dump-storage", {})
        assert history.wait_change("add", mp_id, PUBLISHED_WITHIN_S), (
            f"Mission Planning's activity {mp_id} was not listed within {PUBLISHED_WITHIN_S} s"
        )

        # 1. An operator adds an activity with arguments at the top.
        reason = "TC-09: add at the top"
        before = simtime.now()
        resp = admin.add(SCID, "set-heater", ARGUMENTS, position=0, reason=reason)
        after = simtime.now()
        assert resp.status_code == 201, f"add: HTTP {resp.status_code}, expected 201"
        added = resp.json().get("activity_id")
        assert isinstance(added, str), "add: the 201 body has no activity_id"
        list_cleanup.append((SCID, added))
        try:
            uuid.UUID(added)
        except ValueError:
            problems.append(f"add: activity_id {added!r} is not a UUID (design.md §2.4)")
        rec = history.wait_change("add", added, PUBLISHED_WITHIN_S)
        problems += _edit_problems(
            history,
            rec,
            what="add",
            position=0,
            user=operator,
            reason=reason,
            before=before,
            after=after,
        )
        if rec is not None:
            entry = admin.find(rec.data, added) or {}
            if entry.get("source") != "operator":
                problems.append(f"add: source {entry.get('source')!r}, expected 'operator'")
            if entry.get("procedure_id") != "set-heater":
                problems.append(f"add: procedure_id {entry.get('procedure_id')!r}")
            try:
                at = simtime.parse(str(entry.get("added_at")))
                if not (before - TOL <= at <= after + TOL):
                    problems.append(
                        f"add: added_at {entry.get('added_at')} is not the time of the edit"
                    )
            except ValueError:
                problems.append(f"add: added_at {entry.get('added_at')!r} is not a time")

        # 2. The list is reordered: Mission Planning's activity goes to the top (Ops Lead).
        reason = "TC-09: reorder"
        before = simtime.now()
        resp = admin.move(SCID, mp_id, 0, reason=reason, headers=admin.OPS_LEAD)
        after = simtime.now()
        assert resp.status_code == 200, f"move: HTTP {resp.status_code}, expected 200"
        rec = history.wait_change("move", mp_id, PUBLISHED_WITHIN_S)
        problems += _edit_problems(
            history,
            rec,
            what="move",
            position=0,
            user=ops_lead,
            reason=reason,
            before=before,
            after=after,
        )

        # 3. The operator removes Mission Planning's activity.
        reason = "TC-09: remove Mission Planning's"
        before = simtime.now()
        resp = admin.remove(SCID, mp_id, reason=reason)
        after = simtime.now()
        assert resp.status_code == 204, f"remove: HTTP {resp.status_code}, expected 204"
        rec = history.wait_change("remove", mp_id, PUBLISHED_WITHIN_S)
        problems += _edit_problems(
            history,
            rec,
            what="remove",
            position=None,
            user=operator,
            reason=reason,
            before=before,
            after=after,
        )

        removal = tap.first(
            lambda r: r.type == names.ACTIVITY_REMOVE and r.data.get("activity_id") == mp_id,
            PUBLISHED_WITHIN_S,
        )
        if removal is None:
            problems.append(f"no {names.ACTIVITY_REMOVE} for {mp_id} within 5 s")
        else:
            problems += kafka.envelope_problems(
                removal,
                type_=names.ACTIVITY_REMOVE,
                source=names.ADMINISTRATOR,
                key=SCID,
                subject=SCID,
            )
            problems += checks.subset_problems(
                {
                    "scid": SCID,
                    "activity_id": mp_id,
                    "procedure_id": "dump-storage",
                    "actor": operator,
                    "reason": reason,
                },
                removal.data,
                "activity.remove",
            )
            problems += _time_problems(removal, before, after, "activity.remove")
            if removal.topic != names.ADMIN_ACTIVITY_TOPIC:  # BD-103
                problems.append(f"activity.remove on {removal.topic}")
        others = tap.records(lambda r: r.type == names.ACTIVITY_REMOVE and r.key == SCID)
        if len(others) != 1:
            problems.append(f"{len(others)} activity.remove events for {SCID}, expected 1")

        # Arguments unchanged in every list since the add, and in the GET.
        history.refresh()
        for version, data in sorted(history.versions.items()):
            entry = admin.find(data, added)
            if entry is not None and not checks.exactly_equal(entry.get("arguments"), ARGUMENTS):
                problems.append(
                    f"list_version {version}: arguments {entry.get('arguments')!r}, "
                    f"sent {ARGUMENTS!r}"
                )
        got = admin.get_list(SCID)
        if got != history.versions.get(got.get("list_version")):
            problems.append(
                "GET …/dynamic-list is not the body of the update with its list_version"
            )
        entry = admin.find(got, added)
        if entry is None or not checks.exactly_equal(entry.get("arguments"), ARGUMENTS):
            problems.append(
                f"GET: the operator's activity is missing or its arguments changed: {entry!r}"
            )
        if mp_id in admin.ids(got):
            problems.append("GET: the removed activity is still listed")

    if web.status("mission-planning", "/readyz") != 200:
        problems.append("mission-planning is not ready after the activity.remove")
    assert not problems, "\n".join(problems)


# --- Arguments reach command-control: increment 4 ----------------------------------------------
# passplan-executive selects the dynamic activity in the next contact's dynamic window
# (automated mode) and sends `passplan.task.execute.v1` (event-catalog.md §2.2), which
# command-control consumes, with `arguments{}` and `activity_id`. The test runs the clock at
# 10x (D-34), up to 2 h simulated, to the next contact of the spacecraft (passplan-executive's
# upcoming view, design.md §2.3), and reads the arguments both in the `task.execute` and in
# command-control's record of the execution (`GET /v1/executions/{id}`, design.md §6.3).

MAX_REAL_WAIT_S = 2 * 3600 / config.MAX_TEST_SPEED + 60  # 2 h simulated, as at 30x before
HEATER_OFF = {"state": "off"}


@pytest.mark.slow  # #49: up to 2 h simulated to a real contact, 3 to 12 min real at 10x
def test_tc09_arguments_reach_command_control_unchanged(
    stack_ready: None, list_cleanup: list[tuple[str, str]], restore_clock
) -> None:
    upcoming = ex.contacts("upcoming", SCID)
    assert upcoming, f"passplan-executive has no upcoming contact for {SCID}"
    first_aos = min(simtime.parse(str(c["aos"])) for c in upcoming)
    window_opens = first_aos + timedelta(seconds=60)  # the demo templates' window start
    real_wait = (window_opens - simtime.now()).total_seconds() / config.MAX_TEST_SPEED + 60
    assert real_wait <= MAX_REAL_WAIT_S, f"next contact of {SCID} is {real_wait:.0f} s real away"

    with kafka.Tap(names.TASK_TOPIC) as tap:
        resp = admin.add(SCID, "set-heater", HEATER_OFF, position=0, reason="TC-09")
        assert resp.status_code == 201, f"add: HTTP {resp.status_code}"
        added = resp.json()["activity_id"]
        list_cleanup.append((SCID, added))
        simtime.set_speed(config.MAX_TEST_SPEED)
        rec = tap.first(
            lambda r: r.type == names.TASK_EXECUTE and r.data.get("activity_id") == added,
            real_wait,
        )
    assert rec is not None, f"no task.execute for {added} by the end of the next dynamic window"
    problems: list[str] = []
    if rec.data.get("procedure_id") != "set-heater":
        problems.append(f"task.execute procedure {rec.data.get('procedure_id')!r}")
    if not checks.exactly_equal(rec.data.get("arguments"), HEATER_OFF):
        problems.append(
            f"task.execute arguments {rec.data.get('arguments')!r}, the list had {HEATER_OFF}"
        )
    execution_id = str(rec.data.get("execution_id"))
    deadline = time.monotonic() + PUBLISHED_WITHIN_S
    while True:
        got = cc.get_execution(execution_id)
        if got.status_code == 200 or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    if got.status_code != 200:
        problems.append(f"command-control GET /v1/executions/{execution_id}: {got.status_code}")
    elif not checks.exactly_equal(got.json().get("arguments"), HEATER_OFF):
        problems.append(
            f"command-control's execution has arguments {got.json().get('arguments')!r}, "
            f"the list had {HEATER_OFF}"
        )
    assert not problems, "\n".join(problems)
