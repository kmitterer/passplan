"""TC-08 (REQ-005, REQ-102): Mission Planning adds activities A and B, and A is delivered twice.
The list is A, B, each once, in both DynamicListModes.

Increment 2 has passplan-administrator's part (design.md §13). **Stand-in:** the test
publishes `mission-planning.activity.add.v1` itself, as Mission Planning would
(support/standins.py), so that it controls the exact inputs, including the duplicate. The
real Mission Planning's own `activity.add` (the daily `spc-load`) is checked in
test_spec_mission_planning_daily.py.

"A is delivered twice" is done both ways it can happen: the same event delivered again (same
CloudEvent `id`, as Kafka's at-least-once delivery can do) and A issued again in a new event
(same `activity_id`, new `id`). design.md §5.3: "An activity ID that is listed, completed or
removed is ignored". After the duplicates the test adds C. All of a spacecraft's events are
on one partition (key SCID), so once C is on the list every duplicate has been handled, and
the test needn't guess how long to wait for an event that must not come.

Checked for each addition (design.md §5.2, §5.3): one `passplan.dynamic-list.update.v1` with
change {add, activity_id}, `list_version` one more than the list before it, the activity at
the end of the list as it was, `source` `mission-planning`, `added_at` equal to the add
event's `time`, procedure and arguments unchanged; and `GET …/dynamic-list` returns the same
body as the update with the same `list_version`.

"In both DynamicListModes" needs passplan-executive's `PUT /v1/selections/dynamic-list-mode`
(increment 6), so that test is `xfail(strict=True)`.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from support import admin, checks, content, kafka, lists, names, simtime, standins
from support import http as web

pytestmark = [pytest.mark.tc("TC-08"), pytest.mark.req("REQ-005", "REQ-102")]

SCID = "111"
HANDLED_WITHIN_S = 5.0  # real; design.md §5.5: within 2 s of the activity.add, tests allow 5 s


def _a_b_a(scid: str, cleanup: list[tuple[str, str]], label: str) -> list[str]:
    a, b, c = (content.new_id(f"{label}-{x}") for x in "abc")
    plan = {
        a: ("no-operation", {}),
        b: ("set-heater", {"state": "on"}),
        c: ("dump-storage", {}),
    }
    cleanup += [(scid, x) for x in plan]
    baseline = admin.get_list(scid)
    problems: list[str] = []
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        history = lists.ListHistory(tap, scid, baseline)
        events: dict[str, dict[str, Any]] = {}
        events[a] = standins.mp_add(scid, a, *plan[a])
        events[b] = standins.mp_add(scid, b, *plan[b])
        standins.mp_add(scid, a, *plan[a], event=events[a])  # the same event again
        standins.mp_add(scid, a, *plan[a])  # A issued again, in a new event
        events[c] = standins.mp_add(scid, c, *plan[c])

        sentinel = tap.first(lists.is_change(scid, "add", c), HANDLED_WITHIN_S)
        if sentinel is None:
            return [
                f"{label}: C ({c}) not added within {HANDLED_WITHIN_S} s; seen: "
                + ", ".join(r.describe() for r in tap.records(lists.is_list_update(scid)))
            ]
        history.refresh()

        for activity_id, (procedure_id, arguments) in plan.items():
            mentions = tap.records(
                lambda r, x=activity_id: (
                    r.key == scid and (r.data.get("change") or {}).get("activity_id") == x
                )
            )
            adds = [r for r in mentions if (r.data.get("change") or {}).get("kind") == "add"]
            if len(mentions) != 1 or len(adds) != 1:
                problems.append(
                    f"{label}: {activity_id} caused {len(mentions)} list updates "
                    f"({len(adds)} adds); expected exactly one add"
                )
            if not adds:
                continue
            rec = adds[0]
            problems += kafka.envelope_problems(
                rec,
                type_=names.DYNAMIC_LIST_UPDATE,
                source=names.ADMINISTRATOR,
                key=scid,
                subject=scid,
            )
            change_problems, _ = history.check_change(rec, position=None)
            problems += [f"{label}: {p}" for p in change_problems]
            entry = admin.find(rec.data, activity_id) or {}
            if entry.get("source") != "mission-planning":
                problems.append(f"{label}: {activity_id} source {entry.get('source')!r}")
            if entry.get("procedure_id") != procedure_id:
                problems.append(f"{label}: {activity_id} procedure {entry.get('procedure_id')!r}")
            if not checks.exactly_equal(entry.get("arguments"), arguments):
                problems.append(
                    f"{label}: {activity_id} arguments {entry.get('arguments')!r}, "
                    f"sent {arguments!r}"
                )
            added_at = entry.get("added_at")
            if not added_at or simtime.parse(added_at) != simtime.parse(
                events[activity_id]["time"]
            ):
                problems.append(
                    f"{label}: {activity_id} added_at {added_at!r}, the add event's "
                    f"time was {events[activity_id]['time']!r}"
                )
            if rec.data.get("changed_by") != "mission-planning":
                problems.append(f"{label}: {activity_id} changed_by {rec.data.get('changed_by')!r}")

        got = admin.get_list(scid)
        same_version = history.versions.get(got.get("list_version"))
        deadline = time.monotonic() + 5
        while same_version is None and time.monotonic() < deadline:
            time.sleep(0.2)
            history.refresh()
            same_version = history.versions.get(got.get("list_version"))
        if same_version != got:
            problems.append(
                f"{label}: GET …/dynamic-list (list_version {got.get('list_version')}) is not the "
                f"body of the dynamic-list.update with that list_version"
            )
        mine = [x for x in admin.ids(got) if x in plan]
        if mine != [a, b, c]:
            problems.append(
                f"{label}: the list holds {mine} of ours, expected [A, B, C] = {[a, b, c]}"
            )
    return problems


def test_tc08_activities_are_listed_once_in_the_order_added(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    problems = _a_b_a(SCID, list_cleanup, "tc08")
    assert not problems, "\n".join(problems)


# --- DynamicListMode: increment 6 --------------------------------------------------------------
# PUT /v1/selections/dynamic-list-mode (design.md §2.3) carries `scids` and `reason` (§2.3);
# the name of the mode field isn't specified. This assumes `dynamic_list_mode` with the
# values of the scenario file (`automated`, `manual`, design.md §6.1), and that
# GET /v1/spacecraft lists each spacecraft with its `dynamic_list_mode`. To be reviewed when
# increment 6 is detailed.


def _executive_modes() -> dict[str, str]:
    with web.client(names.EXECUTIVE) as c:
        resp = c.get("/v1/spacecraft")
    assert resp.status_code == 200, (
        f"passplan-executive GET /v1/spacecraft: HTTP {resp.status_code}"
    )
    return {
        str(s.get("scid")): s.get("dynamic_list_mode")
        for s in admin.collection(resp.json(), "spacecraft")
    }


def _set_mode(scid: str, mode: str) -> None:
    with web.client(names.EXECUTIVE) as c:
        resp = c.put(
            "/v1/selections/dynamic-list-mode",
            json={"scids": [scid], "dynamic_list_mode": mode, "reason": "TC-08"},
            headers=admin.OPERATOR,
        )
    assert resp.is_success, f"PUT /v1/selections/dynamic-list-mode {mode}: HTTP {resp.status_code}"


@pytest.mark.xfail(
    strict=True, reason="increment 6: DynamicListMode is set through passplan-executive"
)
def test_tc08_list_is_the_same_in_both_dynamic_list_modes(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    original = _executive_modes().get(SCID)
    assert original in ("automated", "manual"), f"{SCID} has DynamicListMode {original!r}"
    problems: list[str] = []
    try:
        for mode in ("manual", "automated"):
            _set_mode(SCID, mode)
            assert _executive_modes().get(SCID) == mode, f"{SCID} did not change to {mode}"
            problems += _a_b_a(SCID, list_cleanup, f"tc08-{mode}")
    finally:
        _set_mode(SCID, original)
    assert not problems, "\n".join(problems)
