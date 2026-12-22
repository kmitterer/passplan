"""TC-06 (REQ-007, REQ-101): a template is changed and a procedure retired, while contacts are
upcoming and one is active. Within 5 s (real), upcoming contacts are checked again and
re-forecast, and activities using the retired procedure are marked invalid. The active
contact is unchanged.

Increment 2 has the catalog side (design.md §13): passplan-administrator publishes the
change and the retirement within 5 s (real) of the file change, and its API reflects them in
the same time. Increment 4 has passplan-executive's checks (design.md §4.2, §4.8): upcoming
contacts rebuilt, activities naming the retired procedure marked invalid with an
`activity-invalid` alert, the active contact left as it is. The re-forecast needs
increment 6 (forecasts, design.md §4.8), so that test is marked `xfail(strict=True)`: it
must fail until then, and passing early is reported as a failure.

How the 5 s is measured: from the moment the change is complete on disk (one atomic rename
into the mounted `content/` folder, support/content.py) to the moment the event reaches a
Kafka consumer on the host. passplan-administrator reads the folders every 2 s (design.md
§5.1), so up to 2 s of the 5 s are its polling.

What is changed. The test writes its own `zz-test-*` template and procedure (design.md §5.5),
so the demo content is never touched in increment 2. Creating them
is also checked, because REQ-101 asks for every addition to be published.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
import yaml

from support import admin, checks, content, kafka, lists, names, rf, simtime
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-06")]

WITHIN_S = 5.0  # TC-06, real


@pytest.fixture
def catalog_tap(content_guard: None) -> Iterator[kafka.Tap]:
    with kafka.Tap(names.PROCEDURE_TOPIC, names.TEMPLATE_TOPIC) as tap:
        yield tap


def _of(type_: str, key: str, **data: Any):
    def pred(r: kafka.Record) -> bool:
        return r.key == key and r.type == type_ and all(r.data.get(k) == v for k, v in data.items())

    return pred


def _tombstone(topic: str, key: str):
    return lambda r: r.topic == topic and r.key == key and r.tombstone


def _wait_api(path: str, ok, deadline: float) -> tuple[bool, Any]:
    """Poll a GET until `ok(response)` or the deadline (monotonic). Returns (ok, last)."""
    last: Any = None
    while True:
        try:
            last = admin.get(path)
            if ok(last):
                return True, last
        except Exception as exc:  # reported below
            last = exc
        if time.monotonic() > deadline:
            return False, last
        time.sleep(0.1)


def _describe(resp: Any) -> str:
    return f"HTTP {resp.status_code}" if hasattr(resp, "status_code") else repr(resp)


@pytest.mark.req("REQ-101")
def test_tc06_changed_template_is_published_and_served_within_5s(
    catalog_tap: kafka.Tap, report: list[str]
) -> None:
    ct = content.new_id("tpl")
    v1 = content.template_body(ct, version=1)
    v2 = content.template_body(ct, version=2, tx_off_offset_s=-45)
    problems: list[str] = []
    try:
        content.write_template(ct, v1)
        first = catalog_tap.first(_of(names.TEMPLATE_UPDATE, ct), WITHIN_S)
        assert first is not None, f"no {names.TEMPLATE_UPDATE} for new template {ct} in 5 s"
        problems += kafka.envelope_problems(
            first, type_=names.TEMPLATE_UPDATE, source=names.ADMINISTRATOR, key=ct
        )
        problems += checks.subset_problems(v1, first.data, "template.update v1")

        changed_at = time.monotonic()
        content.write_template(ct, v2)
        second = catalog_tap.first(_of(names.TEMPLATE_UPDATE, ct, version=2), WITHIN_S)
        assert second is not None, (
            f"no {names.TEMPLATE_UPDATE} with version 2 for {ct} within 5 s of the change"
        )
        elapsed = second.received_mono - changed_at
        report.append(f"TC-06 template change published after {elapsed:.2f} s real")
        problems += kafka.envelope_problems(
            second, type_=names.TEMPLATE_UPDATE, source=names.ADMINISTRATOR, key=ct
        )
        problems += checks.subset_problems(v2, second.data, "template.update v2")
        rev1, rev2 = first.data.get("revision"), second.data.get("revision")
        problems += checks.revision_problems(rev1, "template.update v1")
        problems += checks.revision_problems(rev2, "template.update v2")
        if rev1 == rev2:
            problems.append(f"revision did not change with the file: {rev1!r} -> {rev2!r}")

        ok, last = _wait_api(
            f"/v1/templates/{ct}",
            lambda r: r.status_code == 200 and r.json().get("version") == 2,
            changed_at + WITHIN_S,
        )
        if not ok:
            problems.append(
                f"GET /v1/templates/{ct} not at version 2 within 5 s: {_describe(last)}"
            )
        else:
            problems += checks.subset_problems(v2, last.json(), f"GET /v1/templates/{ct}")
            if last.json().get("revision") != rev2:
                problems.append("GET revision differs from the published revision")
        others = catalog_tap.records(_of(names.TEMPLATE_UPDATE, ct))
        if len(others) != 2:
            problems.append(f"{len(others)} template.update events for {ct}, expected 2")
    finally:
        content.remove_template(ct)
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-101")
def test_tc06_retired_procedure_is_published_and_withdrawn_within_5s(
    catalog_tap: kafka.Tap, report: list[str]
) -> None:
    pid = content.new_id("proc")
    meta = content.procedure_meta(pid, version=3, constraints=["battery_soc >= 25"])
    problems: list[str] = []
    try:
        content.write_procedure(pid, meta)
        update = catalog_tap.first(_of(names.PROCEDURE_UPDATE, pid), WITHIN_S)
        assert update is not None, f"no {names.PROCEDURE_UPDATE} for new procedure {pid} in 5 s"
        problems += kafka.envelope_problems(
            update, type_=names.PROCEDURE_UPDATE, source=names.ADMINISTRATOR, key=pid
        )
        problems += checks.subset_problems(meta, update.data, "procedure.update")
        revision = update.data.get("revision")
        problems += checks.revision_problems(revision, "procedure.update")

        ok, last = _wait_api(
            f"/v1/procedures/{pid}", lambda r: r.status_code == 200, time.monotonic() + WITHIN_S
        )
        if not ok:
            problems.append(
                f"GET /v1/procedures/{pid} not 200 after it was published: {_describe(last)}"
            )
        else:
            problems += checks.subset_problems(meta, last.json(), f"GET /v1/procedures/{pid}")
            script = admin.get(f"/v1/procedures/{pid}/script")
            if script.status_code != 200:
                problems.append(f"GET /v1/procedures/{pid}/script: HTTP {script.status_code}")
            elif script.text.replace("\r\n", "\n") != content.SCRIPT:
                problems.append("GET …/script does not return the script file unchanged")

        retired_at = time.monotonic()
        content.remove_procedure(pid)
        retire = catalog_tap.first(_of(names.PROCEDURE_RETIRE, pid), WITHIN_S)
        tomb = catalog_tap.first(_tombstone(names.PROCEDURE_TOPIC, pid), WITHIN_S)
        if retire is None:
            problems.append(f"no {names.PROCEDURE_RETIRE} for {pid} within 5 s of removing it")
        else:
            report.append(
                f"TC-06 procedure retirement published after "
                f"{retire.received_mono - retired_at:.2f} s real"
            )
            problems += kafka.envelope_problems(
                retire, type_=names.PROCEDURE_RETIRE, source=names.ADMINISTRATOR, key=pid
            )
            problems += checks.subset_problems(
                {"procedure_id": pid, "version": 3, "revision": revision},
                retire.data,
                "procedure.retire",
            )
        if tomb is None:
            problems.append(f"no tombstone for key {pid} within 5 s of removing it")
        elif retire is not None and (tomb.partition, tomb.offset) < (
            retire.partition,
            retire.offset,
        ):
            problems.append("the tombstone came before procedure.retire")

        ok, last = _wait_api(
            f"/v1/procedures/{pid}", lambda r: r.status_code == 404, retired_at + WITHIN_S
        )
        if not ok:
            problems.append(
                f"GET /v1/procedures/{pid} still not 404 5 s after retirement: {_describe(last)}"
            )
        listed = admin.get("/v1/procedures")
        if listed.status_code != 200:
            problems.append(f"GET /v1/procedures: HTTP {listed.status_code}")
        elif pid in {p.get("procedure_id") for p in admin.collection(listed.json(), "procedures")}:
            problems.append(f"GET /v1/procedures still lists {pid} after retirement")
    finally:
        content.remove_procedure(pid)
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------------------------
# passplan-executive's part, increment 4: checked again and marked invalid.
# ---------------------------------------------------------------------------------------------

REBUILT_WITHIN_S = 5.0  # TC-06, real, from the change on disk
MOVED_ARCHIVE_S = -20  # archive-telemetry from LOS to LOS - 20 s in version 2


def _earliest(detail: dict[str, Any] | None, activity_id: str) -> Any:
    for a in (detail or {}).get("activities") or []:
        if a.get("activity_id") == activity_id:
            return a.get("earliest_start")
    return None


@pytest.mark.req("REQ-007")
def test_tc06_executive_rebuilds_upcoming_marks_invalid_and_keeps_active_contact(
    stack_ready: None,
    at_10x: None,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    """Stand-in: a spacecraft of the tests' own (support/rf.py) with contact A, active, and
    contact B, an hour ahead, both of a template of the tests' own (support/executive.py):
    `gep-check` at AOS - 30 s, `r1` at AOS + 30 s using a procedure of the test's own, and
    `archive-telemetry` at LOS. The spacecraft's list holds `dr`, using the same procedure.

    Once A is active (before its dynamic window), version 2 of the template moves
    `archive-telemetry` to LOS - 20 s and the procedure is retired (its folder removed),
    both at once. Within 5 s (real) of that:
    - B shows `archive-telemetry` at its LOS - 20 s (rebuilt, REQ-007);
    - `activity-invalid` alerts name B's `r1` and the listed `dr` (design.md §4.5);
    - A still shows `archive-telemetry` at its LOS (an active contact isn't rebuilt).
    Then A runs to its end: `dr` never starts, and A's `archive-telemetry` starts at LOS."""
    pid = content.new_id("ex-retire")
    content.write_procedure(
        pid, content.procedure_meta(pid, scope="spacecraft", expected_duration_s=10)
    )
    try:
        deadline = time.monotonic() + ex.PUBLISHED_WITHIN_S
        while admin.get(f"/v1/procedures/{pid}").status_code != 200:
            assert time.monotonic() < deadline, f"procedure {pid} not served"
            time.sleep(0.5)
        time.sleep(ex.SETTLE_REAL_S)
        t = ex.add_template(
            ex_templates,
            "tc06",
            [
                ex.Act("gep-check", "gep-check", "aos", -30),
                ex.Act("r1", pid, "aos", 30),
                ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
            ],
        )
        s = rf.StandIn("tc06")
        standins.append(s)
        dr = ex.add_dynamic(s.scid, pid, {}, list_cleanup)
        ex.wait_listed(s.scid, [dr])
        a = ex.soon(s, t, 240)
        b_aos = simtime.now() + timedelta(hours=1)
        b = s.contact(b_aos, b_aos + timedelta(minutes=8), contact_type=t.contact_type)
        problems: list[str] = []
        with kafka.Tap(*ex.TOPICS) as tap:
            seen = ex.Seen(tap, s.scid)
            s.publish([a, b])
            assert seen.wait(names.CONTACT_START, simtime.real_s(60), contact_id=a.contact_id), (
                f"no contact.start for {a.contact_id}"
            )
            v2 = ex.Template(
                t.contact_type,
                [
                    *[x for x in t.acts if x.activity_id != "archive-telemetry"],
                    ex.Act("archive-telemetry", "archive-telemetry", "los", MOVED_ARCHIVE_S),
                ],
                t.window,
                version=2,
            )
            content.write_template(v2.contact_type, v2.body())
            content.remove_procedure(pid)
            changed = time.monotonic()

            want_b = simtime.fmt(v2.act("archive-telemetry").at(b))

            def rebuilt(x: dict | None) -> bool:
                got = _earliest(x, "archive-telemetry")
                return got is not None and simtime.parse(str(got)) == simtime.parse(want_b)

            ok, body_b = ex.wait_contact(b.contact_id, rebuilt, REBUILT_WITHIN_S)
            if ok:
                report.append(f"TC-06 B rebuilt after {time.monotonic() - changed:.2f} s real")
            else:
                problems.append(
                    f"B: archive-telemetry at {_earliest(body_b, 'archive-telemetry')!r} 5 s "
                    f"after the change, expected {want_b}"
                )
            for what, pred in (
                (
                    "B's r1",
                    lambda r: (
                        ex.refs(r).get("activity_id") == "r1"
                        and ex.refs(r).get("contact_id") == b.contact_id
                    ),
                ),
                ("the listed dr", lambda r: ex.refs(r).get("activity_id") == dr),
            ):
                left = max(changed + REBUILT_WITHIN_S - time.monotonic(), 0.0)
                found = tap.first(
                    lambda r, pred=pred: (
                        r.key == s.scid
                        and r.type == names.ALERT_RAISE
                        and r.data.get("code") == "activity-invalid"
                        and pred(r)
                    ),
                    left,
                )
                if found is None:
                    problems.append(f"no activity-invalid alert for {what} within 5 s")
            body_a = ex.contact(a.contact_id)
            got_a = _earliest(body_a, "archive-telemetry")
            if got_a is None or simtime.parse(str(got_a)) != a.los:
                problems.append(f"A (active): archive-telemetry now at {got_a!r}, expected LOS")
            ex.run_past(a)
            ce_id, p = ex.lifecycle_problems(seen, a)
            problems += p
            if ce_id:
                if seen.execute_of(ce_id, dr):
                    problems.append("dr (retired procedure) was started")
                arch = seen.execute_of(ce_id, "archive-telemetry")
                problems += ex.near(arch[0] if arch else None, a.los, "A: archive-telemetry")
    finally:
        content.remove_procedure(pid)
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------------------------
# passplan-executive's part, increment 6: the re-forecast.
#
# This test follows event-catalog.md §2.4
# (`passplan.forecast.update.v1`: contacts[contact_id, activities[activity_id, kind,
# projected_start, projected_end, or why it won't fit]]) and design.md §2.3's routes, and must
# be reviewed against those details when they are written. Until increment 6 it fails at the
# forecast route, before it changes anything.
# It changes the tracked `content/templates/nominal.yaml` (tx-off from LOS - 30 s to LOS - 40 s)
# and always puts the original bytes back (support/content.py backups).
# ---------------------------------------------------------------------------------------------

EXECUTIVE = names.EXECUTIVE
NEW_TX_OFF_OFFSET_S = -40


def _executive_items(path: str, name: str, **params: str) -> list[dict[str, Any]]:
    with web.client(EXECUTIVE) as c:
        resp = c.get(path, params=params)
    assert resp.status_code == 200, (
        f"passplan-executive GET {path} {params}: HTTP {resp.status_code}"
    )
    return admin.collection(resp.json(), name)


def _contact_detail(contact_id: str) -> dict[str, Any]:
    with web.client(EXECUTIVE) as c:
        resp = c.get(f"/v1/contacts/{contact_id}")
    assert resp.status_code == 200, f"GET /v1/contacts/{contact_id}: HTTP {resp.status_code}"
    return resp.json()


def _template_part(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """What a template fixes about each activity of a contact (not its progress)."""
    keep = ("activity_id", "procedure_id", "arguments", "earliest_start")
    return [
        {k: a[k] for k in keep if k in a}
        for a in detail.get("activities", [])
        if a.get("kind", "template") == "template"
    ]


@pytest.mark.req("REQ-007")
@pytest.mark.xfail(
    strict=True,
    reason="increment 6: passplan-executive's forecasts (design.md §4.8)",
)
def test_tc06_executive_revalidates_upcoming_and_keeps_active_contact(
    content_guard: None,
) -> None:
    upcoming = _executive_items("/v1/contacts", "contacts", view="upcoming")
    active = _executive_items("/v1/contacts", "contacts", view="active")
    assert active, "TC-06 needs an active contact"
    nominal = [c for c in upcoming if c.get("contact_type") == "nominal"]
    assert nominal, "TC-06 needs an upcoming contact of type nominal"
    target = nominal[0]
    scid, target_id = str(target["scid"]), target["contact_id"]
    active_id = active[0]["contact_id"]
    active_before = _template_part(_contact_detail(active_id))
    # Before anything is changed: without forecasts (increment 6) the test would change the
    # demo's nominal template for nothing, and passplan-executive would rebuild every
    # upcoming contact twice.
    with web.client(EXECUTIVE) as c:
        forecast = c.get(f"/v1/spacecraft/{scid}/forecast")
    assert forecast.status_code == 200, (
        f"GET /v1/spacecraft/{scid}/forecast: HTTP {forecast.status_code}"
    )

    pid = content.new_id("proc")
    added: str | None = None
    nominal_path = content.templates_dir() / "nominal.yaml"
    original = nominal_path.read_text(encoding="utf-8")
    body = yaml.safe_load(original)
    for act in body["activities"]:
        if act["procedure_id"] == "tx-off":
            act["earliest_start"]["offset_s"] = NEW_TX_OFF_OFFSET_S
    body["version"] = int(body["version"]) + 1
    try:
        with kafka.Tap(names.PROCEDURE_TOPIC, names.DYNAMIC_LIST_TOPIC) as tap:
            content.write_procedure(pid)
            assert tap.first(_of(names.PROCEDURE_UPDATE, pid), WITHIN_S), "procedure not published"
            resp = admin.add(scid, pid, {}, reason="TC-06: uses a procedure about to be retired")
            assert resp.status_code == 201, f"add: HTTP {resp.status_code}"
            added = resp.json()["activity_id"]
            assert tap.first(lists.is_change(scid, "add", added), WITHIN_S), "list not published"

        with kafka.Tap(names.FORECAST_TOPIC) as ftap:
            content.backup_and_replace(
                "templates/nominal.yaml", yaml.safe_dump(body, sort_keys=False)
            )
            content.remove_procedure(pid)

            def reforecast(r: kafka.Record) -> bool:
                if r.key != scid or r.type != names.FORECAST_UPDATE:
                    return False
                contacts = {c.get("contact_id"): c for c in r.data.get("contacts", [])}
                contact = contacts.get(target_id)
                if contact is None:
                    return False
                acts = {a.get("activity_id"): a for a in contact.get("activities", [])}
                tx_off = next((a for a in acts.values() if a.get("activity_id") == "tx-off"), None)
                los = target.get("los")
                if tx_off is None or los is None or "projected_start" not in tx_off:
                    return False
                expected = simtime.parse(los).timestamp() + NEW_TX_OFF_OFFSET_S
                moved = abs(simtime.parse(tx_off["projected_start"]).timestamp() - expected) <= 2
                invalid = added not in acts or "projected_start" not in acts[added]
                return moved and invalid

            fc = ftap.first(reforecast, WITHIN_S)
            assert fc is not None, (
                f"no forecast for {scid} within 5 s showing tx-off at LOS {NEW_TX_OFF_OFFSET_S} s "
                f"and the activity using retired {pid} not projected"
            )
        assert _template_part(_contact_detail(active_id)) == active_before, (
            f"active contact {active_id} changed with the template"
        )
    finally:
        content.restore_backups()
        content.remove_procedure(pid)
        if added:
            admin.remove(scid, added, reason="acceptance-test cleanup")
