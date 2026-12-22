"""Supporting checks (not test cases) of passplan-administrator's dynamic lists: design.md
§2.3 (roles, problem+json, Idempotency-Key), §2.4 (unknown body fields), §5.2 and §5.3
(add, remove, move, `activity.complete`, `list_version`, empty lists), §5.5 (details settled
during increment 2: headers, positions, arguments, idempotency, latency), and event-catalog.md
§4 (`activity.remove` for every removed activity, an operator's included).

**Stand-ins:** activities "from Mission Planning" are published by the test as Mission
Planning would, and `passplan.activity.complete.v1` as passplan-executive will from
increment 4 (support/standins.py).

A refused request must change nothing: the list's `list_version` is the same afterwards.
These checks use two spacecraft of their own, outside the scenario (any valid SCID has a list,
§5.5): from increment 4 passplan-executive runs the dynamic activities of the scenario's
spacecraft in their contacts, which would take the tests' activities off the list.
"""

from __future__ import annotations

import random
import time
import uuid

import httpx
import pytest

from support import admin, checks, content, kafka, lists, names, standins

_SESSION = uuid.uuid4().hex[:8]
SCID = f"{content.TEST_PREFIX}lists-a-{_SESSION}"
SCID_B = f"{content.TEST_PREFIX}lists-b-{_SESSION}"
WITHIN_S = 5.0  # real; design.md §5.5: published within 2 s of the cause, tests allow 5 s
QUIET_S = 5.0  # how long to watch for an event that must not come


def _mp_listed(
    scid: str,
    cleanup: list[tuple[str, str]],
    procedure_id: str = "no-operation",
    arguments: dict | None = None,
) -> str:
    """Put one Mission Planning activity on the list (stand-in) and wait until it is listed."""
    activity_id = content.new_id("mp")
    cleanup.append((scid, activity_id))
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        standins.mp_add(scid, activity_id, procedure_id, arguments or {})
        assert tap.first(lists.is_change(scid, "add", activity_id), WITHIN_S), (
            f"stand-in activity {activity_id} not listed on {scid} within {WITHIN_S} s"
        )
    return activity_id


def _problem(resp: httpx.Response, status: int, what: str) -> list[str]:
    problems = []
    if resp.status_code != status:
        problems.append(f"{what}: HTTP {resp.status_code}, expected {status}")
    elif not admin.is_problem(resp):
        problems.append(f"{what}: {status} is not application/problem+json (design.md §2.3)")
    return problems


# design.md §5.5: edits need a non-empty X-Demo-User and an X-Demo-Role of operator or
# ops-lead; anything else is 403.
BAD_ROLES = {
    "no headers": {},
    "user only": {"X-Demo-User": "verifier-operator"},
    "role only": {"X-Demo-Role": "operator"},
    "empty user": {"X-Demo-User": "", "X-Demo-Role": "operator"},
    "empty user ops-lead": {"X-Demo-User": "", "X-Demo-Role": "ops-lead"},
    "role admin": {"X-Demo-User": "verifier-operator", "X-Demo-Role": "admin"},
    "role Operator": {"X-Demo-User": "verifier-operator", "X-Demo-Role": "Operator"},
    "empty role": {"X-Demo-User": "verifier-operator", "X-Demo-Role": ""},
}


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-103")
@pytest.mark.parametrize("headers", list(BAD_ROLES.values()), ids=list(BAD_ROLES))
def test_spec_edits_without_a_user_and_an_operator_or_ops_lead_role_get_403(
    headers: dict[str, str], stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    listed = _mp_listed(SCID, list_cleanup)
    version = admin.get_list(SCID)["list_version"]
    problems = (
        _problem(admin.add(SCID, "no-operation", {}, headers=headers), 403, "add")
        + _problem(admin.move(SCID, listed, 0, headers=headers), 403, "move")
        + _problem(admin.remove(SCID, listed, headers=headers), 403, "remove")
    )
    after = admin.get_list(SCID)
    if after["list_version"] != version or listed not in admin.ids(after):
        problems.append(
            f"a refused edit changed the list (list_version {version} -> {after['list_version']})"
        )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-103")
def test_spec_edits_of_an_activity_that_is_not_listed_get_404(stack_ready: None) -> None:
    missing = str(uuid.uuid4())
    problems = _problem(admin.remove(SCID, missing, reason="x"), 404, "remove") + _problem(
        admin.move(SCID, missing, 0), 404, "move"
    )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-101", "REQ-103")
def test_spec_add_refuses_unknown_and_retired_procedures_with_422(
    content_guard: None, list_cleanup: list[tuple[str, str]]
) -> None:
    version = admin.get_list(SCID)["list_version"]
    problems = _problem(
        admin.add(SCID, content.new_id("no-such-procedure"), {}), 422, "add unknown procedure"
    )
    pid = content.new_id("retired")
    with kafka.Tap(names.PROCEDURE_TOPIC) as tap:
        content.write_procedure(pid)
        assert tap.first(lambda r: r.key == pid and r.type == names.PROCEDURE_UPDATE, WITHIN_S), (
            f"procedure {pid} not published"
        )
        content.remove_procedure(pid)
        assert tap.first(lambda r: r.key == pid and r.type == names.PROCEDURE_RETIRE, WITHIN_S), (
            f"procedure {pid} not retired"
        )
    resp = admin.add(SCID, pid, {})
    if resp.status_code == 201:
        list_cleanup.append((SCID, resp.json().get("activity_id", "")))
    problems += _problem(resp, 422, "add retired procedure")
    if admin.get_list(SCID)["list_version"] != version:
        problems.append("a refused add changed the list")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §2.4")
@pytest.mark.req("REQ-103")
def test_spec_edit_bodies_refuse_unknown_and_missing_fields_with_422(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    listed = _mp_listed(SCID, list_cleanup)
    version = admin.get_list(SCID)["list_version"]
    problems = []
    for what, resp in [
        (
            "add with unknown field 'priority'",
            admin.add(SCID, "no-operation", {}, extra={"priority": 1}),
        ),
        ("add with mistyped 'positon'", admin.add(SCID, "no-operation", {}, extra={"positon": 0})),
        ("add without procedure_id", admin.add(SCID, None, {})),
        ("move with unknown field 'note'", admin.move(SCID, listed, 0, extra={"note": "x"})),
    ]:
        if resp.status_code == 201:
            list_cleanup.append((SCID, resp.json().get("activity_id", "")))
        problems += _problem(resp, 422, what)
    if admin.get_list(SCID)["list_version"] != version:
        problems.append("a refused request changed the list")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-102", "REQ-103")
def test_spec_operator_add_without_position_goes_to_the_end(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    _mp_listed(SCID, list_cleanup)
    baseline = admin.get_list(SCID)
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        history = lists.ListHistory(tap, SCID, baseline)
        resp = admin.add(SCID, "no-operation", {}, headers=admin.OPS_LEAD)
        assert resp.status_code == 201, f"add: HTTP {resp.status_code}"
        added = resp.json()["activity_id"]
        list_cleanup.append((SCID, added))
        rec = history.wait_change("add", added, WITHIN_S)
        assert rec is not None, f"no dynamic-list.update for {added} within {WITHIN_S} s"
        problems, _ = history.check_change(rec, position=None)
        if "reason" in rec.data:
            problems.append(
                "an add without a reason published a reason (optional fields are "
                "left out, design.md §2.4)"
            )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-104")
def test_spec_activity_complete_drops_the_activity_for_good(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """Stand-ins for passplan-executive's `activity.complete` and Mission Planning's adds."""
    done = _mp_listed(SCID, list_cleanup, "dump-storage")
    baseline = admin.get_list(SCID)
    problems: list[str] = []
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        history = lists.ListHistory(tap, SCID, baseline)
        standins.executive_complete(SCID, done, "dump-storage")
        rec = history.wait_change("complete", done, WITHIN_S)
        assert rec is not None, f"no dynamic-list.update (complete) for {done} within {WITHIN_S} s"
        change_problems, _ = history.check_change(rec)
        problems += change_problems
        problems += kafka.envelope_problems(
            rec,
            type_=names.DYNAMIC_LIST_UPDATE,
            source=names.ADMINISTRATOR,
            key=SCID,
            subject=SCID,
        )
        if rec.data.get("changed_by") != "passplan-executive":
            problems.append(
                f"changed_by {rec.data.get('changed_by')!r}, expected 'passplan-executive'"
            )

        # A completed ID added again by Mission Planning is ignored (design.md §5.3).
        sentinel = content.new_id("mp-sentinel")
        list_cleanup.append((SCID, sentinel))
        standins.mp_add(SCID, done, "dump-storage", {})
        standins.mp_add(SCID, sentinel, "no-operation", {})
        if tap.first(lists.is_change(SCID, "add", sentinel), WITHIN_S) is None:
            problems.append(f"the sentinel activity was not listed within {WITHIN_S} s")
        if tap.records(lists.is_change(SCID, "add", done)):
            problems.append(f"completed activity {done} was listed again")
    problems += _problem(admin.remove(SCID, done, reason="x"), 404, "remove a completed activity")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-102", "REQ-104", "REQ-105")
def test_spec_removed_activity_is_not_listed_again_and_its_completion_changes_no_list(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """Stand-ins as above. design.md §5.3: an `activity.complete` for an activity already
    removed changes only the record, so no list is published; an ID that was removed is
    ignored if Mission Planning adds it again."""
    gone = _mp_listed(SCID_B, list_cleanup)
    problems: list[str] = []
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        resp = admin.remove(SCID_B, gone, reason="check")
        assert resp.status_code == 204, f"remove: HTTP {resp.status_code}"
        assert tap.first(lists.is_change(SCID_B, "remove", gone), WITHIN_S), "removal not published"
        standins.executive_complete(SCID_B, gone, "no-operation")
        sentinel = content.new_id("mp-sentinel")
        list_cleanup.append((SCID_B, sentinel))
        standins.mp_add(SCID_B, gone, "no-operation", {})
        standins.mp_add(SCID_B, sentinel, "no-operation", {})
        if tap.first(lists.is_change(SCID_B, "add", sentinel), WITHIN_S) is None:
            problems.append(f"the sentinel activity was not listed within {WITHIN_S} s")
        time.sleep(QUIET_S)
        later = tap.records(
            lambda r: (
                r.key == SCID_B
                and (r.data.get("change") or {}).get("activity_id") == gone
                and (r.data.get("change") or {}).get("kind") != "remove"
            )
        )
        problems += [
            f"after its removal, {gone} caused {r.describe()} "
            f"({(r.data.get('change') or {}).get('kind')})"
            for r in later
        ]
    assert not problems, "\n".join(problems)


@pytest.mark.spec("event-catalog §4")
@pytest.mark.req("REQ-105")
def test_spec_removing_an_operators_activity_also_publishes_activity_remove(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    resp = admin.add(SCID_B, "no-operation", {}, reason="to be removed")
    assert resp.status_code == 201, f"add: HTTP {resp.status_code}"
    added = resp.json()["activity_id"]
    list_cleanup.append((SCID_B, added))
    with kafka.Tap(names.ADMIN_ACTIVITY_TOPIC) as tap:
        resp = admin.remove(SCID_B, added, reason="operator's own", headers=admin.OPS_LEAD)
        assert resp.status_code == 204, f"remove: HTTP {resp.status_code}"
        rec = tap.first(
            lambda r: r.type == names.ACTIVITY_REMOVE and r.data.get("activity_id") == added,
            WITHIN_S,
        )
    assert rec is not None, f"no activity.remove for operator-added {added} within {WITHIN_S} s"
    problems = kafka.envelope_problems(
        rec, type_=names.ACTIVITY_REMOVE, source=names.ADMINISTRATOR, key=SCID_B, subject=SCID_B
    ) + checks.subset_problems(
        {
            "scid": SCID_B,
            "activity_id": added,
            "procedure_id": "no-operation",
            "actor": admin.OPS_LEAD["X-Demo-User"],
            "reason": "operator's own",
        },
        rec.data,
        "activity.remove",
    )
    if rec.topic != names.ADMIN_ACTIVITY_TOPIC:  # BD-103
        problems.append(f"activity.remove on {rec.topic}, expected {names.ADMIN_ACTIVITY_TOPIC}")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.2")
@pytest.mark.req("REQ-005", "REQ-102")
def test_spec_argument_values_keep_their_json_types(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §5.2: argument values are strings, numbers or booleans. Mission Planning's
    arguments (stand-in) are listed unchanged, types included: "1" stays a string, 3 an
    integer, 2.5 a decimal, true a boolean."""
    arguments = {
        "text": "1",
        "integer": 3,
        "negative": -7,
        "decimal": 2.5,
        "flag": True,
        "off": False,
        "unicode": "Svalbard \u2013 \u00f8",
    }
    listed = _mp_listed(SCID_B, list_cleanup, "no-operation", arguments)
    entry = admin.find(admin.get_list(SCID_B), listed)
    assert entry is not None, f"{listed} is not listed"
    assert checks.exactly_equal(entry.get("arguments"), arguments), (
        f"arguments changed: sent {arguments!r}, listed {entry.get('arguments')!r}"
    )


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-102")
def test_spec_spacecraft_without_a_list_has_an_empty_list_at_version_0(stack_ready: None) -> None:
    """design.md §5.5: any valid SCID has a list; passplan-administrator doesn't check SCIDs
    against the scenario. A SCID outside the scenario has an empty list at list_version 0."""
    scid = f"9{random.randint(10000, 99999)}"
    resp = admin.get_list_response(scid)
    assert resp.status_code == 200, f"GET dynamic list of {scid}: HTTP {resp.status_code}"
    body = resp.json()
    problems = admin.list_body_problems(body, scid, f"GET {scid}")
    if body.get("list_version") != 0 or body.get("activities") != []:
        problems.append(
            f"expected an empty list at list_version 0, got version "
            f"{body.get('list_version')!r} with {len(body.get('activities') or [])} "
            f"activities"
        )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-103")
def test_spec_add_with_the_same_idempotency_key_adds_once(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §2.3, §5.5: a repeated `Idempotency-Key` on an add returns the first response
    (same status, same `activity_id`) and changes nothing: one add is published and the
    repeat publishes no list."""
    key = str(uuid.uuid4())
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        first = admin.add(SCID_B, "no-operation", {}, idempotency_key=key)
        assert first.status_code == 201, f"first add: HTTP {first.status_code}"
        first_id = first.json()["activity_id"]
        list_cleanup.append((SCID_B, first_id))
        tap.first(lists.is_change(SCID_B, "add", first_id), WITHIN_S)
        second = admin.add(SCID_B, "no-operation", {}, idempotency_key=key)
        if second.is_success:
            second_id = second.json().get("activity_id")
            if second_id and second_id != first_id:
                list_cleanup.append((SCID_B, second_id))
        else:
            second_id = None
        time.sleep(QUIET_S)
        # Every change this test's user made (Mission Planning's daily cycle may change the
        # same list meanwhile, so list_version alone can't tell).
        changes = tap.records(
            lambda r: r.key == SCID_B and r.data.get("changed_by") == admin.OPERATOR["X-Demo-User"]
        )
    problems = []
    if second.status_code != first.status_code or second_id != first_id:
        problems.append(
            f"repeat with the same Idempotency-Key: HTTP {second.status_code}, "
            f"activity {second_id}, first was {first_id}"
        )
    if len(changes) != 1:
        problems.append(
            f"{len(changes)} list changes published for one Idempotency-Key: "
            + ", ".join(str((r.data.get("change") or {}).get("kind")) for r in changes)
        )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-103")
def test_spec_position_beyond_the_end_means_the_end(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §5.5: a `position` beyond the end of the list means the end, for an add and
    for a move."""
    first = _mp_listed(SCID, list_cleanup)
    _mp_listed(SCID, list_cleanup)
    baseline = admin.get_list(SCID)
    far = len(baseline["activities"]) + 5
    problems: list[str] = []
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        history = lists.ListHistory(tap, SCID, baseline)
        resp = admin.add(SCID, "no-operation", {}, position=far, reason="far add")
        assert resp.status_code == 201, f"add at position {far}: HTTP {resp.status_code}"
        added = resp.json()["activity_id"]
        list_cleanup.append((SCID, added))
        rec = history.wait_change("add", added, WITHIN_S)
        if rec is None:
            problems.append(f"no dynamic-list.update for the add within {WITHIN_S} s")
        else:
            problems += history.check_change(rec, position=None)[0]

        far = len(history.latest()["activities"]) + 5
        resp = admin.move(SCID, first, far, reason="far move")
        if resp.status_code != 200:
            problems.append(f"move to position {far}: HTTP {resp.status_code}, expected 200")
        else:
            rec = history.wait_change("move", first, WITHIN_S)
            if rec is None:
                problems.append(f"no dynamic-list.update for the move within {WITHIN_S} s")
            else:
                problems += history.check_change(rec, position=None)[0]
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-103")
def test_spec_negative_position_gets_422(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §5.5: a negative `position` is 422, for an add and for a move, and changes
    nothing."""
    listed = _mp_listed(SCID, list_cleanup)
    version = admin.get_list(SCID)["list_version"]
    add = admin.add(SCID, "no-operation", {}, position=-1)
    if add.status_code == 201:
        list_cleanup.append((SCID, add.json().get("activity_id", "")))
    problems = _problem(add, 422, "add at position -1") + _problem(
        admin.move(SCID, listed, -1), 422, "move to position -1"
    )
    after = admin.get_list(SCID)
    if after["list_version"] != version:
        problems.append(
            f"a refused edit changed the list (list_version {version} -> {after['list_version']})"
        )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.5")
@pytest.mark.req("REQ-005", "REQ-103")
def test_spec_operator_arguments_are_not_checked_against_the_procedures_arguments(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §5.5 (BD-32): an operator's arguments are not checked against the
    procedure's argument names. An add with a name the procedure doesn't declare, and one
    without a declared argument, are both accepted and listed with their arguments unchanged."""
    cases = [
        ("set-heater", {"state": "on", "not_declared": 1}),
        ("set-heater", {}),
        ("no-operation", {"anything": "x", "flag": False}),
    ]
    problems: list[str] = []
    added: list[tuple[str, dict]] = []
    for pid, arguments in cases:
        resp = admin.add(SCID_B, pid, arguments, reason="arguments")
        if resp.status_code != 201:
            problems.append(f"add {pid} {arguments}: HTTP {resp.status_code}, expected 201")
            continue
        aid = resp.json()["activity_id"]
        list_cleanup.append((SCID_B, aid))
        added.append((aid, arguments))
    listed = admin.get_list(SCID_B)
    for aid, arguments in added:
        entry = admin.find(listed, aid)
        if entry is None:
            problems.append(f"{aid} is not listed")
        elif not checks.exactly_equal(entry.get("arguments"), arguments):
            problems.append(f"{aid}: sent {arguments!r}, listed {entry.get('arguments')!r}")
    assert not problems, "\n".join(problems)
