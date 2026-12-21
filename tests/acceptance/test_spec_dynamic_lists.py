"""Supporting checks (not test cases) of passplan-administrator's dynamic lists: design.md
§2.3 (roles, problem+json, Idempotency-Key), §2.4 (unknown body fields), §5.2 and §5.3
(add, remove, move, `activity.complete`, `list_version`, empty lists), and event-catalog.md
§4 (`activity.remove` for every removed activity, an operator's included).

**Stand-ins:** activities "from Mission Planning" are published by the test as Mission
Planning would, and `passplan.activity.complete.v1` as passplan-executive will from
increment 4 (support/standins.py).

A refused request must change nothing: the list's `list_version` is the same afterwards.
These checks use spacecraft 109 and 110, which no test case uses.
"""

from __future__ import annotations

import random
import time
import uuid

import httpx
import pytest

from support import admin, checks, content, kafka, lists, names, standins

SCID = "110"
SCID_B = "109"
WITHIN_S = 5.0  # real, as in test_tc09_operator_edits.py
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
        assert tap.first(lists.is_change(scid, "add", activity_id), 10.0), (
            f"stand-in activity {activity_id} not listed on {scid} within 10 s"
        )
    return activity_id


def _problem(resp: httpx.Response, status: int, what: str) -> list[str]:
    problems = []
    if resp.status_code != status:
        problems.append(f"{what}: HTTP {resp.status_code}, expected {status}")
    elif not admin.is_problem(resp):
        problems.append(f"{what}: {status} is not application/problem+json (design.md §2.3)")
    return problems


BAD_ROLES = {
    "no headers": {},
    "user only": {"X-Demo-User": "verifier-operator"},
    "role admin": {"X-Demo-User": "verifier-operator", "X-Demo-Role": "admin"},
    "role Operator": {"X-Demo-User": "verifier-operator", "X-Demo-Role": "Operator"},
    "empty role": {"X-Demo-User": "verifier-operator", "X-Demo-Role": ""},
}


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-103")
@pytest.mark.parametrize("headers", list(BAD_ROLES.values()), ids=list(BAD_ROLES))
def test_spec_edits_without_operator_or_ops_lead_role_get_403(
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
        if tap.first(lists.is_change(SCID, "add", sentinel), 10.0) is None:
            problems.append("the sentinel activity was not listed within 10 s")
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
        if tap.first(lists.is_change(SCID_B, "add", sentinel), 10.0) is None:
            problems.append("the sentinel activity was not listed within 10 s")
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
    with kafka.Tap(names.ACTIVITY_TOPIC) as tap:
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


@pytest.mark.spec("design §5.3")
@pytest.mark.req("REQ-102")
def test_spec_spacecraft_without_a_list_has_an_empty_list_at_version_0(stack_ready: None) -> None:
    """Assumes passplan-administrator answers for any valid SCID, not only the scenario's
    (the spec doesn't say it knows the scenario's spacecraft)."""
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


@pytest.mark.spec("design §2.3")
@pytest.mark.req("REQ-103")
def test_spec_add_with_the_same_idempotency_key_adds_once(
    stack_ready: None, list_cleanup: list[tuple[str, str]]
) -> None:
    """design.md §2.3: requests that change something accept an `Idempotency-Key` header. Read
    as: the same key again returns the first result and changes nothing more."""
    key = str(uuid.uuid4())
    with kafka.Tap(names.DYNAMIC_LIST_TOPIC) as tap:
        first = admin.add(SCID_B, "no-operation", {}, idempotency_key=key)
        assert first.status_code == 201, f"first add: HTTP {first.status_code}"
        first_id = first.json()["activity_id"]
        list_cleanup.append((SCID_B, first_id))
        second = admin.add(SCID_B, "no-operation", {}, idempotency_key=key)
        if second.is_success:
            second_id = second.json().get("activity_id")
            if second_id:
                list_cleanup.append((SCID_B, second_id))
        else:
            second_id = None
        tap.first(lists.is_change(SCID_B, "add", first_id), WITHIN_S)
        time.sleep(2.0)
        adds = tap.records(
            lambda r: (
                r.key == SCID_B
                and (r.data.get("change") or {}).get("kind") == "add"
                and r.data.get("changed_by") == admin.OPERATOR["X-Demo-User"]
            )
        )
    problems = []
    if not second.is_success or second_id != first_id:
        problems.append(
            f"repeat with the same Idempotency-Key: HTTP {second.status_code}, "
            f"activity {second_id}, first was {first_id}"
        )
    if len(adds) != 1:
        problems.append(f"{len(adds)} operator adds published for one Idempotency-Key")
    assert not problems, "\n".join(problems)
