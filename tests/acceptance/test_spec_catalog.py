"""Supporting checks (not test cases) of the catalog: design.md §5.1 (content files, revisions,
invalid files, startup), §5.2 (catalog events), §6.2 (demo content) and §2.3 (catalog API).

Demo content (design.md §6.2): ten procedures and two templates, each published as its latest
value on the compacted catalog topics (not retired), with the table's scope, expected
duration, hazardous flag and constraints, and the templates' activities as test-cases.md §1
(Nominal contact, CONOPS §4.3) and §6.2 (blind-acquisition) give them. Constraints are
compared with runs of spaces made single.

Invalid files are written as `zz-test-*` items (support/content.py) and removed afterwards.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from support import admin, checks, compose, config, content, kafka, logs, names
from support import http as web

WITHIN_S = 5.0  # real, TC-06
QUIET_S = 6.0  # three of passplan-administrator's 2 s reads

# design.md §6.2: procedure -> (scope, expected_duration_s, hazardous, constraints)
DEMO_PROCEDURES: dict[str, tuple[str, int, bool, list[str]]] = {
    "gep-check": ("ground", 10, False, []),
    "tx-on": ("spacecraft", 20, False, ["battery_soc >= 20"]),
    "no-operation": ("spacecraft", 10, False, []),
    "health-check": ("spacecraft", 20, False, []),
    "tx-off": ("spacecraft", 15, False, []),
    "archive-telemetry": ("ground", 20, False, []),
    "spc-load": ("spacecraft", 60, False, ["battery_soc >= 30"]),
    "dump-storage": ("spacecraft", 120, False, ["storage_used_pct > 0"]),
    "set-heater": ("spacecraft", 15, False, []),
    "thruster-burn": ("spacecraft", 90, True, ["battery_soc >= 50"]),
}

WINDOW = {"start": {"ref": "aos", "offset_s": 60}, "end": {"ref": "los", "offset_s": -60}}
# test-cases.md §1 (Nominal contact) and design.md §6.2 (blind-acquisition):
# (procedure_id, ref, offset_s) in template order.
DEMO_TEMPLATES: dict[str, list[tuple[str, str, int]]] = {
    "nominal": [
        ("gep-check", "aos", -30),
        ("tx-on", "aos", 30),
        ("no-operation", "aos", 30),
        ("health-check", "aos", 30),
        ("tx-off", "los", -30),
        ("archive-telemetry", "los", 0),
    ],
    "blind-acquisition": [
        ("tx-on", "aos", 0),
        ("no-operation", "aos", 30),
        ("health-check", "aos", 30),
        ("tx-off", "los", -30),
        ("archive-telemetry", "los", 0),
    ],
}


def _norm(constraints: Any) -> Any:
    if not isinstance(constraints, list):
        return constraints
    return [" ".join(str(c).split()) for c in constraints]


def _procedure_problems(pid: str, data: dict[str, Any], where: str) -> list[str]:
    scope, duration, hazardous, constraints = DEMO_PROCEDURES[pid]
    problems = checks.subset_problems(
        {
            "procedure_id": pid,
            "scope": scope,
            "expected_duration_s": duration,
            "hazardous": hazardous,
        },
        data,
        where,
    )
    if _norm(data.get("constraints")) != constraints:
        problems.append(f"{where}.constraints {data.get('constraints')!r}, expected {constraints}")
    for field, kind in (
        ("version", int),
        ("revision", str),
        ("description", str),
        ("arguments", list),
    ):
        if not isinstance(data.get(field), kind) or isinstance(data.get(field), bool):
            problems.append(f"{where}.{field} missing or not {kind.__name__}")
    if pid == "set-heater" and "state" not in (data.get("arguments") or []):
        problems.append(f"{where}.arguments {data.get('arguments')!r} lacks 'state' (§6.2)")
    return problems


def _template_problems(ct: str, data: dict[str, Any], where: str) -> list[str]:
    problems = checks.subset_problems({"contact_type": ct, "dynamic_window": WINDOW}, data, where)
    for field, kind in (("version", int), ("revision", str), ("description", str)):
        if not isinstance(data.get(field), kind) or isinstance(data.get(field), bool):
            problems.append(f"{where}.{field} missing or not {kind.__name__}")
    acts = data.get("activities")
    if not isinstance(acts, list):
        return [*problems, f"{where}.activities is not a list"]
    got = [
        (
            a.get("procedure_id"),
            (a.get("earliest_start") or {}).get("ref"),
            (a.get("earliest_start") or {}).get("offset_s"),
        )
        for a in acts
    ]
    if ct == "blind-acquisition" and got and got[0] == ("gep-check", "aos", -30):
        # design.md §6.2 lists no gep-check for blind-acquisition, while its table says
        # gep-check is used by "templates" (reported as a spec question); either is accepted.
        got = got[1:]
    if got != DEMO_TEMPLATES[ct]:
        problems.append(f"{where}.activities {got}, expected {DEMO_TEMPLATES[ct]}")
    activity_ids = [a.get("activity_id") for a in acts]
    if len(set(activity_ids)) != len(activity_ids) or not all(
        isinstance(i, str) and i for i in activity_ids
    ):
        problems.append(f"{where}: activity_ids {activity_ids} are not unique non-empty strings")
    for i, a in enumerate(acts):
        if not isinstance(a.get("arguments"), dict):
            problems.append(f"{where}.activities[{i}].arguments is not an object")
    return problems


@pytest.fixture(scope="module")
def catalog(stack_ready: None) -> dict[str, dict[str, kafka.Record]]:
    return {
        "procedure": kafka.latest_by_key(kafka.read_topic(names.PROCEDURE_TOPIC)),
        "template": kafka.latest_by_key(kafka.read_topic(names.TEMPLATE_TOPIC)),
    }


@pytest.mark.spec("design §6.2")
@pytest.mark.req("REQ-101")
def test_spec_demo_procedures_and_templates_are_published(
    catalog: dict[str, dict[str, kafka.Record]],
) -> None:
    problems: list[str] = []
    for pid in DEMO_PROCEDURES:
        rec = catalog["procedure"].get(pid)
        if rec is None or rec.tombstone or rec.type != names.PROCEDURE_UPDATE:
            problems.append(
                f"procedure {pid}: latest on {names.PROCEDURE_TOPIC} is "
                f"{rec.describe() if rec else 'nothing'}, expected an update"
            )
            continue
        problems += kafka.envelope_problems(
            rec, type_=names.PROCEDURE_UPDATE, source=names.ADMINISTRATOR, key=pid
        )
        problems += _procedure_problems(pid, rec.data, f"procedure.update {pid}")
    for ct in DEMO_TEMPLATES:
        rec = catalog["template"].get(ct)
        if rec is None or rec.tombstone or rec.type != names.TEMPLATE_UPDATE:
            problems.append(
                f"template {ct}: latest on {names.TEMPLATE_TOPIC} is "
                f"{rec.describe() if rec else 'nothing'}, expected an update"
            )
            continue
        problems += kafka.envelope_problems(
            rec, type_=names.TEMPLATE_UPDATE, source=names.ADMINISTRATOR, key=ct
        )
        problems += _template_problems(ct, rec.data, f"template.update {ct}")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §2.3")
@pytest.mark.req("REQ-101")
def test_spec_catalog_api_serves_what_was_published(
    catalog: dict[str, dict[str, kafka.Record]],
) -> None:
    problems: list[str] = []
    resp = admin.get("/v1/procedures")
    assert resp.status_code == 200, f"GET /v1/procedures: HTTP {resp.status_code}"
    listed = {p.get("procedure_id") for p in admin.collection(resp.json(), "procedures")}
    problems += [f"GET /v1/procedures lacks {p}" for p in DEMO_PROCEDURES if p not in listed]
    for pid in DEMO_PROCEDURES:
        resp = admin.get(f"/v1/procedures/{pid}")
        if resp.status_code != 200:
            problems.append(f"GET /v1/procedures/{pid}: HTTP {resp.status_code}")
            continue
        problems += _procedure_problems(pid, resp.json(), f"GET /v1/procedures/{pid}")
        rec = catalog["procedure"].get(pid)
        if rec is not None and not rec.tombstone:
            for field in ("version", "revision"):
                if resp.json().get(field) != rec.data.get(field):
                    problems.append(f"GET /v1/procedures/{pid} {field} differs from the event")
        script = admin.get(f"/v1/procedures/{pid}/script")
        on_disk = content.procedures_dir() / pid / f"{pid}.py"
        if script.status_code != 200:
            problems.append(f"GET /v1/procedures/{pid}/script: HTTP {script.status_code}")
        elif not on_disk.is_file():
            problems.append(f"content/procedures/{pid}/{pid}.py does not exist")
        elif script.text.replace("\r\n", "\n") != on_disk.read_text("utf-8").replace("\r\n", "\n"):
            problems.append(f"GET /v1/procedures/{pid}/script differs from {pid}.py")
    resp = admin.get("/v1/templates")
    assert resp.status_code == 200, f"GET /v1/templates: HTTP {resp.status_code}"
    listed = {t.get("contact_type") for t in admin.collection(resp.json(), "templates")}
    problems += [f"GET /v1/templates lacks {t}" for t in DEMO_TEMPLATES if t not in listed]
    for ct in DEMO_TEMPLATES:
        resp = admin.get(f"/v1/templates/{ct}")
        if resp.status_code != 200:
            problems.append(f"GET /v1/templates/{ct}: HTTP {resp.status_code}")
            continue
        problems += _template_problems(ct, resp.json(), f"GET /v1/templates/{ct}")
    for path in (
        "/v1/procedures/zz-test-unknown",
        "/v1/procedures/zz-test-unknown/script",
        "/v1/templates/zz-test-unknown",
    ):
        resp = admin.get(path)
        if resp.status_code != 404 or not admin.is_problem(resp):
            problems.append(
                f"GET {path}: HTTP {resp.status_code} "
                f"{resp.headers.get('content-type')}, expected 404 problem+json"
            )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101")
def test_spec_unchanged_content_is_not_published_again(stack_ready: None) -> None:
    """The folders are read every 2 s; the revision tells whether an item changed, so
    unchanged items publish nothing."""
    with kafka.Tap(names.PROCEDURE_TOPIC, names.TEMPLATE_TOPIC) as tap:
        time.sleep(QUIET_S)
        seen = tap.records(lambda r: r.key in DEMO_PROCEDURES or r.key in DEMO_TEMPLATES)
    assert not seen, "catalog events for unchanged demo content: " + ", ".join(
        r.describe() for r in seen
    )


@pytest.fixture
def catalog_tap(content_guard: None) -> Iterator[kafka.Tap]:
    with kafka.Tap(names.PROCEDURE_TOPIC, names.TEMPLATE_TOPIC) as tap:
        yield tap


def _keyed(type_: str, key: str):
    return lambda r: r.key == key and r.type == type_


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101")
def test_spec_removed_template_is_retired_then_tombstoned(catalog_tap: kafka.Tap) -> None:
    ct = content.new_id("tpl")
    try:
        content.write_template(ct)
        update = catalog_tap.first(_keyed(names.TEMPLATE_UPDATE, ct), WITHIN_S)
        assert update is not None, f"new template {ct} not published within {WITHIN_S} s"
        content.remove_template(ct)
        retire = catalog_tap.first(_keyed(names.TEMPLATE_RETIRE, ct), WITHIN_S)
        tomb = catalog_tap.first(lambda r: r.key == ct and r.tombstone, WITHIN_S)
    finally:
        content.remove_template(ct)
    problems: list[str] = []
    if retire is None:
        problems.append(f"no {names.TEMPLATE_RETIRE} within {WITHIN_S} s")
    else:
        problems += kafka.envelope_problems(
            retire, type_=names.TEMPLATE_RETIRE, source=names.ADMINISTRATOR, key=ct
        )
        problems += checks.subset_problems(
            {
                "contact_type": ct,
                "version": update.data.get("version"),
                "revision": update.data.get("revision"),
            },
            retire.data,
            "template.retire",
        )
    if tomb is None:
        problems.append(f"no tombstone for {ct} within {WITHIN_S} s")
    elif retire is not None and tomb.offset < retire.offset:
        problems.append("the tombstone came before template.retire")
    resp = admin.get(f"/v1/templates/{ct}")
    if resp.status_code != 404:
        problems.append(f"GET /v1/templates/{ct} after retirement: HTTP {resp.status_code}")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101", "REQ-005")
def test_spec_template_naming_an_unknown_procedure_is_still_published(
    catalog_tap: kafka.Tap,
) -> None:
    ct = content.new_id("tpl")
    body = content.template_body(ct)
    body["activities"].append(
        {
            "activity_id": "ghost",
            "procedure_id": content.new_id("missing"),
            "arguments": {},
            "earliest_start": {"ref": "los", "offset_s": -10},
        }
    )
    try:
        content.write_template(ct, body)
        update = catalog_tap.first(_keyed(names.TEMPLATE_UPDATE, ct), WITHIN_S)
    finally:
        content.remove_template(ct)
    assert update is not None, "a template naming an unknown procedure was not published"
    problems = checks.subset_problems(body, update.data, "template.update")
    assert not problems, "\n".join(problems)


def _rejections() -> int:
    """How many `content-rejected` warn lines passplan-administrator has logged so far."""
    count = 0
    for line in compose.logs(names.ADMINISTRATOR):
        try:
            fields = logs.flatten(json.loads(line))
        except (ValueError, AttributeError):
            continue
        if fields.get("event.action") == "content-rejected" and fields.get("log.level") == "warn":
            count += 1
    return count


INVALID = {
    "bad YAML": lambda pid: {"yaml_text": "procedure_id: [unclosed\nversion: 1\n"},
    "missing field": lambda pid: {
        "yaml_text": "procedure_id: " + pid + "\nversion: 1\ndescription: no scope\n"
    },
    "ID not the folder name": lambda pid: {"meta": content.procedure_meta(pid + "-other")},
}


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101")
@pytest.mark.parametrize("kind", list(INVALID))
def test_spec_invalid_procedure_is_logged_and_treated_as_absent(
    kind: str, catalog_tap: kafka.Tap
) -> None:
    pid = content.new_id("bad")
    before = _rejections()
    try:
        content.write_procedure(pid, **INVALID[kind](pid))
        time.sleep(QUIET_S)
        published = catalog_tap.records(lambda r: r.key is not None and r.key.startswith(pid))
        api = admin.get(f"/v1/procedures/{pid}")
    finally:
        content.remove_procedure(pid)
    problems = [f"published for an invalid file: {r.describe()}" for r in published]
    if api.status_code != 404:
        problems.append(f"GET /v1/procedures/{pid}: HTTP {api.status_code}, expected 404")
    if _rejections() <= before:
        problems.append("no warn log line with event.action content-rejected")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101")
def test_spec_procedure_that_becomes_invalid_is_retired(catalog_tap: kafka.Tap) -> None:
    pid = content.new_id("spoilt")
    try:
        content.write_procedure(pid)
        assert catalog_tap.first(_keyed(names.PROCEDURE_UPDATE, pid), WITHIN_S), "not published"
        content.write_procedure(pid, yaml_text="procedure_id: " + pid + "\nversion: [\n")
        retire = catalog_tap.first(_keyed(names.PROCEDURE_RETIRE, pid), WITHIN_S)
        tomb = catalog_tap.first(lambda r: r.key == pid and r.tombstone, WITHIN_S)
    finally:
        content.remove_procedure(pid)
    problems = []
    if retire is None:
        problems.append(f"no {names.PROCEDURE_RETIRE} within {WITHIN_S} s of the file going bad")
    if tomb is None:
        problems.append(f"no tombstone within {WITHIN_S} s of the file going bad")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §5.1")
@pytest.mark.req("REQ-101")
@pytest.mark.destructive
def test_spec_restart_publishes_only_differences(content_guard: None, report: list[str]) -> None:
    """On startup passplan-administrator compares the files with the revisions it last
    published and publishes only the differences: after a restart with unchanged content,
    nothing; a procedure added while it was down is published once it is back."""
    pid = content.new_id("while-down")
    with kafka.Tap(names.PROCEDURE_TOPIC, names.TEMPLATE_TOPIC) as tap:
        try:
            compose.stop(names.ADMINISTRATOR)
            content.write_procedure(pid)
        finally:
            compose.start(names.ADMINISTRATOR)
        statuses = web.wait_until_ready([names.ADMINISTRATOR], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"passplan-administrator not ready again: {statuses}"
        added = tap.first(_keyed(names.PROCEDURE_UPDATE, pid), WITHIN_S + 5)
        time.sleep(QUIET_S)
        try:
            content.remove_procedure(pid)
            tap.first(_keyed(names.PROCEDURE_RETIRE, pid), WITHIN_S)
        finally:
            content.remove_procedure(pid)
        republished = tap.records(lambda r: r.key in DEMO_PROCEDURES or r.key in DEMO_TEMPLATES)
    problems = [f"republished unchanged item after restart: {r.describe()}" for r in republished]
    if added is None:
        problems.append(
            f"procedure {pid}, added while passplan-administrator was down, was not "
            f"published after it started"
        )
    assert not problems, "\n".join(problems)
