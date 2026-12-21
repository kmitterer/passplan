"""Supporting checks (not test cases) of Mission Planning's daily cycle, design.md §6.1 (BD-36,
BD-37): every day at `daily_at` (12:00:00) Mission Planning publishes for each spacecraft a
schedule from then to the end of the next day, writes the next day's load file and adds the
`spc-load` activity.

Reaching 12:00. If simulated time is before the scenario's first 12:00, the clock runs at
60x until 2 simulated minutes before it, then at 10x (test-cases.md §1's speed, so the 2 s
tolerance on event times means what it says) until 12:00 and the events are out; then the
clock is put back as it was. From a fresh scenario (00:00) that is about 12 min real: these
checks are marked `slow` (deselect with `-m "not slow"`). If 12:00 has already passed, the
latest daily cycle is checked from what is on the topics and on disk, without waiting.

For the cycle at day D 12:00 (`load_date` = D + 1), for each of the 12 spacecraft:
- a schedule with horizon 12:00 D to the end of D + 1 and the next `schedule_version`,
  published at 12:00 (up to 20 s simulated later); contacts that were in the previous
  version (same AOS and LOS) keep their contact ID, and an ID keeps its AOS and LOS ("same
  IDs across versions"); every contact of the previous version whose LOS is after 12:00 is
  in the new one, a contact in progress at 12:00 included (a schedule is a snapshot);
- `mission-planning.activity.add.v1` with `activity_id` `spc-load-<scid>-<D+1>`, procedure
  `spc-load`, arguments exactly {loadfile, load_date, schedule_version}: `loadfile` the
  absolute path `/data/loads/<scid>/<D+1>.json` (the folder is mounted at the same path in
  mission-planning and command-control), `load_date` "D+1", `schedule_version` that of the
  schedule of the same cycle; published at 12:00 (up to 20 s simulated later);
- the load file exists in the host's `data/loads/` (the mount's source) and holds scid,
  load_date, schedule_version and `contacts[contact_id, antenna, aos, los]`: exactly the
  schedule's contacts with AOS on D + 1;
- passplan-administrator lists the `spc-load` at the end of the spacecraft's list, with
  source `mission-planning` and `added_at` the add event's time.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest

from support import admin, checks, clock, content, kafka, names, planning, simtime
from support import http as web

pytestmark = [
    pytest.mark.spec("design §6.1"),
    pytest.mark.req("REQ-703", "REQ-102"),
    pytest.mark.slow,
]

MAX_REAL_S = 15 * 60.0
EVENTS_WAIT_S = 60.0


@dataclass
class Cycle:
    at: datetime
    load_date: str
    schedules: dict[str, kafka.Record] = field(default_factory=dict)
    previous: dict[str, kafka.Record] = field(default_factory=dict)
    adds: dict[str, kafka.Record] = field(default_factory=dict)
    listed: dict[str, kafka.Record] = field(default_factory=dict)


def _starts_at(rec: kafka.Record, at: datetime) -> bool:
    try:
        return simtime.parse(str((rec.data.get("horizon") or {}).get("start"))) == at
    except ValueError:
        return False


def _collect(cycle: Cycle) -> bool:
    by_scid = planning.schedule_events()
    for scid in planning.SCIDS:
        recs = by_scid.get(scid, [])
        this = next((r for r in recs if _starts_at(r, cycle.at)), None)
        if this is not None:
            cycle.schedules[scid] = this
            version = this.data.get("schedule_version")
            prev = next(
                (
                    r
                    for r in recs
                    if isinstance(version, int) and r.data.get("schedule_version") == version - 1
                ),
                None,
            )
            if prev is not None:
                cycle.previous[scid] = prev
    for rec in kafka.read_topic(names.MP_ACTIVITY_TOPIC):
        if rec.type != names.MP_ACTIVITY_ADD or rec.key is None:
            continue
        if rec.data.get("activity_id") == f"spc-load-{rec.key}-{cycle.load_date}":
            cycle.adds.setdefault(rec.key, rec)
    for rec in kafka.read_topic(names.DYNAMIC_LIST_TOPIC):
        change = rec.data.get("change") or {}
        if (
            rec.key is not None
            and change.get("kind") == "add"
            and change.get("activity_id") == f"spc-load-{rec.key}-{cycle.load_date}"
        ):
            cycle.listed.setdefault(rec.key, rec)
    return all(len(d) == len(planning.SCIDS) for d in (cycle.schedules, cycle.adds, cycle.listed))


@pytest.fixture(scope="module")
def cycle(stack_ready: None) -> Cycle:
    scenario = content.scenario()
    start = simtime.parse(scenario["clock"]["start_time"])
    first = planning.day_start(start) + planning.daily_time(scenario)
    if first < start:
        first += timedelta(days=1)
    with web.client("sim-clock") as c:
        before = clock.get_clock(c, "sim-clock")
    try:
        now = simtime.now()
        if now < first:
            target = first
            simtime.run_until(target, MAX_REAL_S)
        else:
            target = first + timedelta(days=(now - first) // timedelta(days=1))
        result = Cycle(at=target, load_date=(target + timedelta(days=1)).date().isoformat())
        deadline = time.monotonic() + EVENTS_WAIT_S
        while not _collect(result) and time.monotonic() < deadline:
            time.sleep(2.0)
        return result
    finally:
        resp = clock.put_clock(before.speed, before.paused)
        assert resp.is_success, f"could not restore the clock: HTTP {resp.status_code}"


# The spec gives no bound on how long one cycle (12 schedules, 12 load files, 12 adds) may
# take. Allowed: 2 s real at the 10x the clock runs at near 12:00, so 20 s simulated, and
# never before 12:00.
CYCLE_WITHIN = timedelta(seconds=20)


def _at_cycle_time(rec: kafka.Record, cycle: Cycle, what: str) -> list[str]:
    t = simtime.parse(str((rec.value or {}).get("time")))
    if not timedelta(0) <= t - cycle.at <= CYCLE_WITHIN:
        return [
            f"{what}: published at {(rec.value or {}).get('time')}, expected "
            f"{simtime.fmt(cycle.at)} to {CYCLE_WITHIN.total_seconds():.0f} s (simulated) later"
        ]
    return []


def test_spec_daily_schedule_runs_to_the_end_of_the_next_day(cycle: Cycle) -> None:
    problems: list[str] = []
    for scid in planning.SCIDS:
        rec = cycle.schedules.get(scid)
        if rec is None:
            problems.append(f"{scid}: no schedule with horizon.start {simtime.fmt(cycle.at)}")
            continue
        h = rec.data.get("horizon") or {}
        if not planning.is_end_of_day(
            str(h.get("end")), planning.day_start(cycle.at) + timedelta(days=1)
        ):
            problems.append(f"{scid}: horizon.end {h.get('end')} is not the end of the next day")
        prev = cycle.previous.get(scid)
        if prev is None:
            problems.append(
                f"{scid}: no schedule_version {rec.data.get('schedule_version')} - 1 "
                f"on the topic before the daily one"
            )
        problems += _at_cycle_time(rec, cycle, f"{scid} schedule")
    assert not problems, "\n".join(problems)


def test_spec_contact_ids_stay_the_same_across_versions(cycle: Cycle) -> None:
    problems: list[str] = []
    for scid, rec in cycle.schedules.items():
        prev = cycle.previous.get(scid)
        if prev is None:
            problems.append(f"{scid}: no previous version to compare with")
            continue
        old = {str(c["contact_id"]): (c["aos"], c["los"]) for c in prev.data.get("contacts", [])}
        new = {str(c["contact_id"]): (c["aos"], c["los"]) for c in rec.data.get("contacts", [])}
        by_times = {v: k for k, v in old.items()}
        for cid, times in new.items():
            if cid in old and old[cid] != times:
                problems.append(f"{scid}: {cid} was {old[cid]}, is now {times}")
            if times in by_times and by_times[times] != cid:
                problems.append(f"{scid}: contact {times} was {by_times[times]}, is now {cid}")
        if not set(old) & set(new):
            problems.append(f"{scid}: no contact in both versions to compare")
    assert not problems, "\n".join(problems)


def test_spec_daily_schedule_keeps_contacts_in_progress_and_to_come(cycle: Cycle) -> None:
    """A schedule is a snapshot (design.md §6.1, BD-08): every contact whose LOS is after the
    horizon start and whose AOS is before its end. So each contact of the previous version
    with LOS after 12:00, one in progress at 12:00 included, is in the new version, and none
    with LOS at or before 12:00 is."""
    problems: list[str] = []
    for scid, rec in cycle.schedules.items():
        prev = cycle.previous.get(scid)
        if prev is None:
            problems.append(f"{scid}: no previous version to compare with")
            continue
        new = {str(c["contact_id"]) for c in rec.data.get("contacts", [])}
        for c in prev.data.get("contacts", []):
            if simtime.parse(str(c["los"])) > cycle.at and str(c["contact_id"]) not in new:
                problems.append(
                    f"{scid}: {c['contact_id']} ({c['aos']}..{c['los']}) is still to end at "
                    f"{simtime.fmt(cycle.at)} but is not in the new version"
                )
        for c in rec.data.get("contacts", []):
            if simtime.parse(str(c["los"])) <= cycle.at:
                problems.append(f"{scid}: {c['contact_id']} ended before the horizon start")
    assert not problems, "\n".join(problems)


def test_spec_daily_spc_load_activity_is_added(cycle: Cycle) -> None:
    problems: list[str] = []
    for scid in planning.SCIDS:
        rec = cycle.adds.get(scid)
        aid = f"spc-load-{scid}-{cycle.load_date}"
        if rec is None:
            problems.append(f"{scid}: no activity.add {aid}")
            continue
        problems += kafka.envelope_problems(
            rec, type_=names.MP_ACTIVITY_ADD, source=names.MISSION_PLANNING, key=scid, subject=scid
        )
        problems += _at_cycle_time(rec, cycle, f"{scid} spc-load add")
        schedule = cycle.schedules.get(scid)
        expected = {
            "scid": scid,
            "activity_id": aid,
            "procedure_id": "spc-load",
            "arguments": {
                "loadfile": f"/data/loads/{scid}/{cycle.load_date}.json",
                "load_date": cycle.load_date,
                "schedule_version": schedule.data.get("schedule_version") if schedule else None,
            },
        }
        if not checks.exactly_equal(rec.data.get("arguments"), expected["arguments"]):
            problems.append(
                f"{scid}: arguments {rec.data.get('arguments')!r}, expected "
                f"{expected['arguments']!r}"
            )
        problems += checks.subset_problems(
            {k: v for k, v in expected.items() if k != "arguments"}, rec.data, f"{scid} add"
        )
    assert not problems, "\n".join(problems)


def test_spec_daily_load_file_is_written(cycle: Cycle) -> None:
    problems: list[str] = []
    for scid in planning.SCIDS:
        path = content.loads_dir() / scid / f"{cycle.load_date}.json"
        if not path.is_file():
            problems.append(f"{scid}: no load file data/loads/{scid}/{cycle.load_date}.json")
            continue
        try:
            body: Any = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            problems.append(f"{scid}: load file is not JSON")
            continue
        schedule = cycle.schedules.get(scid)
        version = schedule.data.get("schedule_version") if schedule else None
        problems += checks.subset_problems(
            {"scid": scid, "load_date": cycle.load_date, "schedule_version": version},
            body,
            f"{scid} load file",
        )
        if not isinstance(body.get("contacts"), list):
            problems.append(f"{scid}: load file has no contacts list")
            continue
        fields = ("contact_id", "antenna", "aos", "los")
        got: set[tuple[str, ...]] = set()
        for i, c in enumerate(body["contacts"]):
            if not isinstance(c, dict) or not all(isinstance(c.get(f), str) for f in fields):
                problems.append(f"{scid}: load file contacts[{i}] lacks {fields}: {c!r}")
                continue
            got.add(tuple(c[f] for f in fields))
        day = cycle.load_date
        expected = {
            tuple(str(c.get(f)) for f in fields)
            for c in (schedule.data.get("contacts", []) if schedule else [])
            if simtime.parse(str(c["aos"])).date().isoformat() == day
        }
        problems += [
            f"{scid}: schedule contact {m} (AOS on {day}) is not in the load file"
            for m in sorted(expected - got)
        ]
        problems += [
            f"{scid}: load file contact {x} is not a schedule contact with AOS on {day}"
            for x in sorted(got - expected)
        ]
    assert not problems, "\n".join(problems)


def test_spec_spc_load_is_listed_at_the_end_by_the_administrator(cycle: Cycle) -> None:
    problems: list[str] = []
    for scid in planning.SCIDS:
        rec = cycle.listed.get(scid)
        aid = f"spc-load-{scid}-{cycle.load_date}"
        if rec is None:
            problems.append(f"{scid}: no dynamic-list.update adding {aid}")
            continue
        problems += admin.list_body_problems(rec.data, scid, f"{scid} list")
        if admin.ids(rec.data)[-1:] != [aid]:
            problems.append(f"{scid}: {aid} is not at the end of the list it was added to")
        entry = admin.find(rec.data, aid) or {}
        add = cycle.adds.get(scid)
        if entry.get("source") != "mission-planning":
            problems.append(f"{scid}: source {entry.get('source')!r}")
        if (
            add is not None
            and entry.get("added_at")
            and simtime.parse(str(entry["added_at"]))
            != simtime.parse(str((add.value or {}).get("time")))
        ):
            problems.append(f"{scid}: added_at {entry.get('added_at')} is not the add's time")
        if add is not None and not checks.exactly_equal(
            entry.get("arguments"), add.data.get("arguments")
        ):
            problems.append(f"{scid}: arguments changed on the way to the list")
    assert not problems, "\n".join(problems)
