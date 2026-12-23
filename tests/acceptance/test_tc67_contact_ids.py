"""TC-67 (REQ-065, REQ-003): contact IDs are identities, `c-<16 hex>` (#28, BD-106, D-43;
design.md §2.4, §6.1, §6.9).

First test, **destructive and slow** (about 10 to 15 min real): a copy of the default
scenario that starts at 11:50 (simulated), so its first daily cycle comes at 12:00, runs at
10x past that cycle, twice from clean (`make clean`, `make up`):
- every `contact_id` in every `contact-schedule.update` matches `^c-[0-9a-f]{16}$`;
- unique within the run: no ID twice in one schedule, and each ID names one contact
  (scid, antenna, AOS, LOS) in the run;
- the same in every schedule version that has the contact: a contact (scid, antenna, AOS,
  LOS) has one ID in all versions, and the run has at least two versions per spacecraft
  (the start and the 12:00 cycle);
- both runs give the same IDs for the same contacts, and the same contacts.

The copy is the test's own git-ignored file `content/scenarios/zz-test-tc67-<hex>.yaml`
(the tracked default.yaml is never edited): default.yaml with `scenario:` set to that name,
`start_time` 11:50 on the first day, and the clock paused at start so a slow start-up
doesn't run past 12:00. Both runs start with `PASSPLAN_SCENARIO=<that name>` (Compose's
`SCENARIO: ${PASSPLAN_SCENARIO:-default}`), so both use the same name, and every ID is also
checked against §6.1's derivation with it (SHA-256 over `<scenario>|<scid>|<site>|<AOS>`,
where each contact first appears). Afterwards the test deletes the file and runs clean +
up without the variable, so the stack is left as `make clean` + `make up` leaves it.

Second test, quick, on a stand-in spacecraft of the tests' own (the TC's "stand-in
schedule"; its SCID is a `zz-test-…` one, not 101):
- version 1: contact X (a `c-<16 hex>` ID); version 2: X moved (new AOS and LOS, same ID):
  updated in place, the same `contact_execution_id`, the new times;
- version 3: X as in version 2 and a contact with the ID `C-101-0001`: the whole schedule
  fails validation and is skipped: one warn `event-rejected` line of passplan-executive
  whose `labels.cloudevent_id` is the event's ID; X unchanged; nothing published naming
  `C-101-0001`; `GET /v1/contacts/C-101-0001` isn't 200 (404, or 422 for the path pattern).

This file is the whole of TC-67 and goes if #28 is cut from increment 8 (the other tests
switch through support/planning.py's PASSPLAN_CONTACT_IDS).
"""

from __future__ import annotations

import re
import time
import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

import pytest
import yaml

from support import config, content, hardening, kafka, logs, names, planning, rf, simtime
from support import executive as ex

pytestmark = [pytest.mark.tc("TC-67"), pytest.mark.req("REQ-065", "REQ-003")]

ID = re.compile(r"^c-[0-9a-f]{16}$")  # TC-67's own pattern, whatever the switch says
DEFAULT = "default"
SCENARIO_VAR = "PASSPLAN_SCENARIO"  # Compose: SCENARIO: ${PASSPLAN_SCENARIO:-default}
START = "2027-01-04T11:50:00.000Z"
CYCLE = "2027-01-04T12:00:00.000Z"
PAST_CYCLE = timedelta(seconds=90)  # simulated: run this far past 12:00
OLD_ID = "C-101-0001"
APPLIED_WITHIN_REAL_S = 5.0  # REQ-007's bound, as TC-02
REJECTED_WITHIN_REAL_S = 10.0  # a bound on waiting for the log line, not a tolerance

Key = tuple[str, str, str, str]  # (scid, antenna, aos, los)


def _copy_of_default(name: str) -> str:
    """default.yaml as `name`, starting at 11:50, paused."""
    text = content.scenario_path(DEFAULT).read_text(encoding="utf-8")
    subs = (
        (re.compile(r"^(scenario:\s*)\S+", re.M), name),
        (re.compile(r'^(\s*start_time:\s*)"[^"]*"', re.M), f'"{START}"'),
        (re.compile(r"^(\s*paused:\s*)\w+", re.M), "true"),
    )
    for pattern, value in subs:
        assert pattern.search(text), f"default.yaml: nothing matches {pattern.pattern}"
        text = pattern.sub(lambda m, v=value: f"{m.group(1)}{v}", text, count=1)
    return text


def _run(label: str, name: str, report: list[str]) -> list[kafka.Record]:
    took = hardening.clean_up(env={SCENARIO_VAR: name})
    at = simtime.now()
    assert simtime.fmt(at) <= CYCLE, f"{label}: the clock is at {simtime.fmt(at)}, past 12:00"
    target = simtime.parse(CYCLE) + PAST_CYCLE
    simtime.set_speed(10)
    simtime.advance_to(
        target,
        then_speed=10,
        max_real_s=(target - at).total_seconds() / config.MAX_TEST_SPEED + 60,
    )
    time.sleep(ex.SETTLE_REAL_S)
    recs = [
        r
        for r in kafka.read_topic(names.SCHEDULE_TOPIC)
        if r.type == names.SCHEDULE_UPDATE and not planning.is_test_scid(r.key)
    ]
    report.append(f"TC-67 {label}: clean start {took:.0f} s real, {len(recs)} schedules")
    return recs


def _ids(
    label: str, recs: list[kafka.Record], name: str, site_of: dict[str, str]
) -> tuple[dict[Key, str], list[str]]:
    """Every contact's ID in the run, and the problems of the run on its own."""
    problems: list[str] = []
    by_key: dict[Key, str] = {}
    owner: dict[str, Key] = {}
    versions: dict[str, set[int]] = {}
    for r in recs:
        scid = str(r.key)
        v = r.data.get("schedule_version")
        versions.setdefault(scid, set()).add(int(v) if isinstance(v, int) else -1)
        where = f"{label} {scid} v{v}"
        contacts = r.data.get("contacts") or []
        counts = Counter(str(c.get("contact_id")) for c in contacts)
        problems += [f"{where}: {cid} twice" for cid, n in counts.items() if n > 1]
        for c in contacts:
            cid = str(c.get("contact_id"))
            if not ID.match(cid):
                problems.append(f"{where}: contact_id {cid!r} doesn't match {ID.pattern}")
            key = (scid, str(c.get("antenna")), str(c.get("aos")), str(c.get("los")))
            if by_key.setdefault(key, cid) != cid:
                problems.append(f"{where}: {key} is {cid} here and {by_key[key]} before")
            if owner.setdefault(cid, key) != key:
                problems.append(f"{where}: {cid} names {key} and {owner[cid]}")
            elif key[1] in site_of and by_key[key] == cid and ID.match(cid):
                want = planning.derived_contact_id(
                    name, scid, site_of[key[1]], simtime.parse(key[2])
                )
                if cid != want:
                    problems.append(f"{where}: {key} is {cid}, §6.1 derives {want}")
    few = sorted(s for s in planning.SCIDS if len(versions.get(s, set())) < 2)
    if few:
        problems.append(f"{label}: fewer than two schedule versions for {few} (no 12:00 cycle?)")
    return by_key, problems


@pytest.mark.destructive
@pytest.mark.slow
def test_tc67_contact_ids_are_identities_and_the_same_in_two_clean_runs(
    report: list[str],
) -> None:
    name = f"{content.TEST_PREFIX}tc67-{uuid.uuid4().hex[:8]}"
    path = content.scenario_path(name)
    text = _copy_of_default(name)
    scenario = yaml.safe_load(text)
    site_of = {a: s for s, ants in planning.sites_of(scenario).items() for a in ants}
    path.write_text(text, encoding="utf-8", newline="\n")
    try:
        recs1 = _run("run 1", name, report)
        recs2 = _run("run 2", name, report)
    finally:
        path.unlink(missing_ok=True)
        hardening.clean_up()  # without PASSPLAN_SCENARIO: the default scenario again
        simtime.set_speed(10)
    ids1, problems = _ids("run 1", recs1, name, site_of)
    ids2, p = _ids("run 2", recs2, name, site_of)
    problems += p
    for key in sorted(set(ids1) | set(ids2)):
        a, b = ids1.get(key), ids2.get(key)
        if a != b:
            problems.append(f"{key}: run 1 {a}, run 2 {b}")
    report.append(f"TC-67: {len(ids1)} contacts in run 1, {len(ids2)} in run 2")
    assert not problems, "\n".join(problems[:50])


def _times(body: dict[str, Any] | None) -> tuple[datetime | None, datetime | None]:
    if not body:
        return None, None
    try:
        return simtime.parse(str(body.get("aos"))), simtime.parse(str(body.get("los")))
    except ValueError:
        return None, None


def test_tc67_a_moved_contact_keeps_its_execution_and_an_old_form_id_is_rejected(
    stack_ready: None,
    at_10x: None,
    standins: list[rf.StandIn],
) -> None:
    s = rf.StandIn("tc67")
    standins.append(s)
    aos = simtime.now() + timedelta(hours=1)
    x = s.contact(aos, aos + timedelta(minutes=8), contact_type="nominal")
    assert ID.match(x.contact_id), f"setup: stand-in ID {x.contact_id}"
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        s.publish([x])
        ok, first = ex.wait_contact(
            x.contact_id, lambda b: ex.state_of(b) == "scheduled", APPLIED_WITHIN_REAL_S
        )
        assert ok, f"setup: {x.contact_id} not scheduled: {first!r}"
        ce_id = (first or {}).get("contact_execution_id")
        moved = rf.Contact(
            x.scid,
            x.contact_id,
            x.antenna,
            x.aos + timedelta(minutes=5),
            x.los + timedelta(minutes=6),
            x.contact_type,
        )
        s.publish([moved])
        ok, body = ex.wait_contact(
            x.contact_id,
            lambda b: _times(b) == (moved.aos, moved.los),
            APPLIED_WITHIN_REAL_S,
        )
        if not ok:
            problems.append(f"moved: {x.contact_id} not updated to the new times: {body!r}")
        if (body or {}).get("contact_execution_id") != ce_id:
            problems.append(
                f"moved: contact_execution_id {(body or {}).get('contact_execution_id')}, "
                f"expected the same {ce_id} (updated in place)"
            )
        if ex.state_of(body) != "scheduled":
            problems.append(f"moved: state {ex.state_of(body)!r}")
        old = s.contact(
            moved.los + timedelta(hours=1),
            moved.los + timedelta(hours=1, minutes=8),
            antenna="SVB-2",
            contact_type="nominal",
            contact_id=OLD_ID,
        )
        event = s.publish([moved, old])
        deadline = time.monotonic() + REJECTED_WITHIN_REAL_S
        while True:
            rejected = [
                x_
                for x_ in logs.with_code(logs.entries(names.EXECUTIVE), "event-rejected")
                if x_.get("labels.cloudevent_id") == event["id"]
            ]
            if rejected or time.monotonic() > deadline:
                break
            time.sleep(0.5)
        if len(rejected) != 1:
            problems.append(f"{len(rejected)} event-rejected lines for the schedule, expected 1")
        elif rejected[0].get("log.level") != "warn":
            problems.append(f"event-rejected at {rejected[0].get('log.level')!r}, expected warn")
        after = ex.contact(x.contact_id)
        if _times(after) != (moved.aos, moved.los) or ex.state_of(after) != "scheduled":
            problems.append(f"after the rejected schedule: {x.contact_id} is {after!r}")
        if (after or {}).get("contact_execution_id") != ce_id:
            problems.append("after the rejected schedule: a new contact execution for X")
        resp = ex.get_contact(OLD_ID)
        if resp.status_code == 200:
            problems.append(f"GET /v1/contacts/{OLD_ID}: 200, the rejected contact was built")
        naming = [r.describe() for r in tap.records() if OLD_ID in str(r.data)]
        if naming:
            problems.append(f"published naming {OLD_ID}: {naming}")
    assert not problems, "\n".join(problems)
