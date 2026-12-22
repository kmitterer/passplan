"""TC-06 (REQ-007, REQ-101): a template is changed and a procedure retired, while contacts are
upcoming and one is active. Within 5 s (real), upcoming contacts are checked again and
re-forecast, and activities using the retired procedure are marked invalid. The active
contact is unchanged.

Increment 2 has the catalog side (design.md §13): passplan-administrator publishes the
change and the retirement within 5 s (real) of the file change, and its API reflects them in
the same time. Increment 4 has passplan-executive's checks (design.md §4.2, §4.8): upcoming
contacts rebuilt, activities naming the retired procedure marked invalid with an
`activity-invalid` alert, the active contact left as it is. Increment 5 adds the re-forecast
(forecasts, design.md §4.8) to the same test: a `passplan.forecast.update` within 5 s with the
moved activity and without the invalid ones. (Until increment 5 a separate test changed the
tracked `nominal.yaml` for this; putting the original bytes back lowered the template's
version, which passplan-executive rightly ignores, so it kept the changed template. Tests
never change tracked content now.)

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

from support import admin, checks, content, kafka, names, rf, simtime
from support import executive as ex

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


def _reforecast(r: kafka.Record, contact_id: str, want: str, invalid: tuple[str, ...]) -> bool:
    """The forecast projects the contact's archive-telemetry at `want` (±2 s) and none of the
    `invalid` activities (event-catalog.md §2.4)."""
    contact = next(
        (c for c in r.data.get("contacts") or [] if c.get("contact_id") == contact_id), None
    )
    if contact is None:
        return False
    acts = {a.get("activity_id"): a for a in contact.get("activities") or []}
    arch = acts.get("archive-telemetry") or {}
    if "projected_start" not in arch:
        return False
    off = simtime.parse(str(arch["projected_start"])) - simtime.parse(want)
    if abs(off.total_seconds()) > ex.TOL_S:
        return False
    return all("projected_start" not in (acts.get(x) or {}) for x in invalid)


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
    - A still shows `archive-telemetry` at its LOS (an active contact isn't rebuilt);
    - a `passplan.forecast.update` for the spacecraft (increment 5, REQ-055) projects B's
      `archive-telemetry` at its LOS - 20 s and projects neither B's `r1` nor `dr`.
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
        with kafka.Tap(*ex.TOPICS, names.FORECAST_TOPIC) as tap:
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
            left = max(changed + REBUILT_WITHIN_S - time.monotonic(), 0.0)
            refc = tap.first(
                lambda r: (
                    r.key == s.scid
                    and r.type == names.FORECAST_UPDATE
                    and r.received_mono >= changed
                    and _reforecast(r, b.contact_id, want_b, ("r1", dr))
                ),
                left,
            )
            if refc is None:
                problems.append(
                    f"no forecast within 5 s with B's archive-telemetry at {want_b} and "
                    "neither r1 nor dr projected"
                )
            else:
                report.append(f"TC-06 B re-forecast after {refc.received_mono - changed:.2f} s")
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
