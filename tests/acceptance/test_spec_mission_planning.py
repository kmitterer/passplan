"""Supporting checks (not test cases) of the scenario and mission-planning: design.md §6.1 and
REQ-703. The daily cycle at 12:00 is in test_spec_mission_planning_daily.py.

- The default scenario file and its visibility CSV have what §6.1 lists: 12 spacecraft
  ("101" to "112"), two sites with three antennas each, initial modes, the clock, planning
  settings, three days of visibilities.
- Every `mission-planning.contact-schedule.update.v1` on the topic (all versions still there):
  envelope; fields; contact IDs in the form support/planning.py selects (#28, BD-106):
  `c-<16 hex>` from increment 8, or, with PASSPLAN_CONTACT_IDS=numbered, the old
  `C-<scid>-<nnnn>` numbered per spacecraft in AOS order without gaps (numbers count
  scheduled contacts only; the "no gaps" check goes with the old form); no two contacts of
  one spacecraft overlap (LOS1 > AOS2 is an overlap, LOS1 = AOS2 is not); on every
  antenna, across spacecraft, at least the turnaround (240 s) from LOS to the next AOS;
  every contact on an antenna of its scenario's sites; contacts in the horizon (LOS after
  its start, AOS before its end); `schedule_version` counting from 1.
- Determinism (REQ-703): the first schedule (scenario start to the end of that day) is
  recomputed from the visibility CSV with §6.1's rule and must be the same, contact for
  contact, including a contact that runs past the end of the horizon (its AOS is before
  the end). The number of a spacecraft's first contact isn't specified, so numbered contact
  IDs are checked as consecutive in AOS order, not against a fixed first number. Identity
  IDs are checked against §6.1's derivation (SHA-256 over
  `<scenario>|<scid>|<site>|<visibility AOS>`).
- After a restart, Mission Planning doesn't publish again what it already published for the
  current cycle (destructive: restarts mission-planning).
"""

from __future__ import annotations

import itertools
import re
import time
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest

from support import compose, config, content, kafka, names, planning, simtime
from support import http as web

pytestmark = [pytest.mark.req("REQ-703")]

FIRST_PUBLISH_WITHIN = timedelta(seconds=60)  # simulated; startup, not a scheduled time


@pytest.fixture(scope="module")
def scenario(stack_ready: None) -> dict[str, Any]:
    return content.scenario("default")


@pytest.fixture(scope="module")
def schedules(stack_ready: None) -> dict[str, list[kafka.Record]]:
    return planning.schedule_events()


@pytest.mark.spec("design §6.1")
def test_spec_default_scenario_file(scenario: dict[str, Any]) -> None:
    problems: list[str] = []
    if scenario.get("scenario") != "default":
        problems.append(f"scenario: {scenario.get('scenario')!r}")
    clk = scenario.get("clock") or {}
    if clk.get("start_time") != "2027-01-04T00:00:00.000Z":
        problems.append(f"clock.start_time {clk.get('start_time')!r} (design.md §3)")
    speed = clk.get("speed")
    if (
        isinstance(speed, bool)
        or not isinstance(speed, (int, float))
        or not 0 < speed <= config.MAX_SPEED
    ):
        problems.append(f"clock.speed {speed!r} is not 0 < s <= {config.MAX_SPEED}")
    if not isinstance(clk.get("paused"), bool):
        problems.append("clock.paused is not a boolean")
    craft = scenario.get("spacecraft") or []
    scids = [str(s.get("scid")) for s in craft]
    if sorted(scids) != planning.SCIDS:
        problems.append(f"spacecraft {scids}, expected {planning.SCIDS}")
    for s in craft:
        if not isinstance(s.get("scid"), str):
            problems.append(f"scid {s.get('scid')!r} is not a string (design.md §2.4)")
        if s.get("dynamic_list_mode") not in ("automated", "manual"):
            problems.append(f"{s.get('scid')}: dynamic_list_mode {s.get('dynamic_list_mode')!r}")
        if not isinstance(s.get("passplan_mode"), str):
            problems.append(f"{s.get('scid')}: passplan_mode missing")
    if planning.sites_of(scenario) != planning.SITES:
        problems.append(f"sites {planning.sites_of(scenario)}, expected {planning.SITES}")
    plan = scenario.get("planning") or {}
    expected_plan = {"daily_at": "12:00:00", "turnaround_s": 240, "contact_type": "nominal"}
    for key, value in expected_plan.items():
        if plan.get(key) != value:
            problems.append(f"planning.{key} {plan.get(key)!r}, expected {value!r}")
    for key in ("activities", "faults"):
        if not isinstance(scenario.get(key), list):
            problems.append(f"{key} is not a list")
    vis_path = content.scenario_path().parent / str(scenario.get("visibilities"))
    if not vis_path.is_file():
        problems.append(f"visibilities file {scenario.get('visibilities')!r} not found")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §6.1")
def test_spec_default_visibilities_cover_three_days_for_12_spacecraft(
    scenario: dict[str, Any],
) -> None:
    vis = planning.visibilities(scenario)
    start = simtime.parse(scenario["clock"]["start_time"])
    problems: list[str] = []
    assert vis, "the visibility file is empty"
    for v in vis:
        if v.scid not in planning.SCIDS or v.site not in planning.SITES or not v.aos < v.los:
            problems.append(f"bad row: {v}")
        if v.contact_type is not None and v.contact_type not in planning.TEMPLATES:
            problems.append(f"row names contact type {v.contact_type!r}, which has no template")
    for scid in planning.SCIDS:
        for site in planning.SITES:
            if not any(v.scid == scid and v.site == site for v in vis):
                problems.append(f"{scid} has no visibility over {site}")
    if min(v.aos for v in vis) < start:
        problems.append("a visibility starts before the scenario")
    if max(v.aos for v in vis) < start + timedelta(days=2, hours=12):
        problems.append(f"visibilities end at {max(v.aos for v in vis)}, not three days")
    count = Counter(v.site for v in vis)
    if count["svalbard"] <= count["fairbanks"]:
        problems.append(f"Svalbard should be on most orbits: {dict(count)}")
    assert not problems, "\n".join(problems[:50])


def _schedule_problems(rec: kafka.Record, scid: str, sites: dict[str, list[str]]) -> list[str]:
    where = f"{scid} v{rec.data.get('schedule_version')}"
    problems = kafka.envelope_problems(
        rec, type_=names.SCHEDULE_UPDATE, source=names.MISSION_PLANNING, key=scid, subject=scid
    )
    d = rec.data
    if d.get("scid") != scid:
        problems.append(f"{where}: data.scid {d.get('scid')!r}")
    if isinstance(d.get("schedule_version"), bool) or not isinstance(
        d.get("schedule_version"), int
    ):
        problems.append(f"{where}: schedule_version is not an integer")
    horizon = d.get("horizon") or {}
    try:
        h_start, h_end = simtime.parse(horizon["start"]), simtime.parse(horizon["end"])
    except (KeyError, ValueError, TypeError):
        return [*problems, f"{where}: horizon {horizon!r} lacks start/end times"]
    contacts = d.get("contacts")
    if not isinstance(contacts, list):
        return [*problems, f"{where}: contacts is not a list"]
    antennas = {a for ants in sites.values() for a in ants}
    previous: dict[str, Any] | None = None
    numbers: list[int] = []
    for c in sorted(contacts, key=lambda c: str(c.get("aos"))):
        cid = str(c.get("contact_id"))
        bad = planning.contact_id_problems(cid, scid)
        problems += [f"{where}: {x}" for x in bad]
        n = planning.contact_number(cid)
        if not bad and n is not None:
            numbers.append(n)
        try:
            aos, los = simtime.parse(str(c["aos"])), simtime.parse(str(c["los"]))
        except (KeyError, ValueError):
            problems.append(f"{where}: {cid} has no valid aos/los")
            continue
        for field in ("aos", "los"):
            if simtime.fmt(simtime.parse(str(c[field]))) != c[field]:
                problems.append(f"{where}: {cid}.{field} is not RFC 3339 Z with ms")
        if not aos < los:
            problems.append(f"{where}: {cid} AOS is not before LOS")
        if c.get("antenna") not in antennas:
            problems.append(f"{where}: {cid} antenna {c.get('antenna')!r} not in the scenario")
        if c.get("contact_type") not in planning.TEMPLATES:
            problems.append(f"{where}: {cid} contact_type {c.get('contact_type')!r}")
        if not (aos < h_end and los > h_start):
            problems.append(
                f"{where}: {cid} ({c['aos']}..{c['los']}) is outside the horizon "
                f"{horizon.get('start')}..{horizon.get('end')}"
            )
        if previous is not None and simtime.parse(str(previous["los"])) > aos:
            problems.append(f"{where}: {previous.get('contact_id')} and {cid} overlap")
        previous = c
    if numbers and numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        problems.append(
            f"{where}: contact numbers are not consecutive in AOS order (no gaps): {numbers}"
        )
    return problems


@pytest.mark.spec("design §6.1")
def test_spec_every_schedule_is_well_formed(
    scenario: dict[str, Any], schedules: dict[str, list[kafka.Record]]
) -> None:
    sites = planning.sites_of(scenario)
    problems: list[str] = []
    missing = [s for s in planning.SCIDS if s not in schedules]
    if missing:
        problems.append(f"no schedule for {missing}")
    for scid, recs in schedules.items():
        if scid not in planning.SCIDS:
            problems.append(f"schedule for unknown spacecraft {scid}")
        versions = [r.data.get("schedule_version") for r in recs]
        distinct = sorted({v for v in versions if isinstance(v, int)})
        if distinct != list(range(1, len(distinct) + 1)):
            problems.append(
                f"{scid}: schedule_versions on the topic are {versions}, expected "
                f"1, 2, … (counting per spacecraft from 1)"
            )
        for version in distinct:  # a version published again (say, after a restart) is equal
            datas = [r.data for r in recs if r.data.get("schedule_version") == version]
            if any(d != datas[0] for d in datas[1:]):
                problems.append(
                    f"{scid}: schedule_version {version} published with different contents"
                )
        for rec in recs:
            problems += _schedule_problems(rec, scid, sites)
    assert not problems, "\n".join(problems[:60])


@pytest.mark.spec("design §6.1")
def test_spec_antennas_keep_the_turnaround_between_contacts(
    scenario: dict[str, Any], schedules: dict[str, list[kafka.Record]]
) -> None:
    """Schedules of one planning run share a horizon; across all spacecraft, contacts on one
    antenna are at least `turnaround_s` apart (LOS to the next AOS)."""
    turnaround = timedelta(seconds=float(scenario["planning"]["turnaround_s"]))
    runs: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for recs in schedules.values():
        for rec in recs:
            h = rec.data.get("horizon") or {}
            runs.setdefault((h.get("start"), h.get("end")), []).extend(rec.data.get("contacts", []))
    assert runs, "no schedules on the topic"
    problems: list[str] = []
    for horizon, contacts in runs.items():
        by_antenna: dict[str, list[dict[str, Any]]] = {}
        for c in contacts:
            by_antenna.setdefault(str(c.get("antenna")), []).append(c)
        for antenna, cs in by_antenna.items():
            cs.sort(key=lambda c: simtime.parse(str(c["aos"])))
            for a, b in itertools.pairwise(cs):
                gap = simtime.parse(str(b["aos"])) - simtime.parse(str(a["los"]))
                if gap < turnaround:
                    problems.append(
                        f"horizon {horizon[0]}: {antenna}: {a.get('contact_id')} LOS {a['los']} "
                        f"to {b.get('contact_id')} AOS {b['aos']} is {gap.total_seconds():.0f} s"
                    )
    assert not problems, "\n".join(problems[:60])


@pytest.mark.spec("design §6.1")
def test_spec_first_schedule_is_computed_from_the_visibilities(
    scenario: dict[str, Any], schedules: dict[str, list[kafka.Record]]
) -> None:
    start = simtime.parse(scenario["clock"]["start_time"])
    first: dict[str, kafka.Record] = {}
    problems: list[str] = []
    for scid in planning.SCIDS:
        rec = next(
            (r for r in schedules.get(scid, []) if r.data.get("schedule_version") == 1), None
        )
        if rec is None:
            problems.append(f"{scid}: schedule_version 1 is no longer on the topic")
            continue
        first[scid] = rec
        h = rec.data.get("horizon") or {}
        if simtime.parse(str(h.get("start"))) != start:
            problems.append(
                f"{scid} v1: horizon.start {h.get('start')}, expected the scenario "
                f"start {scenario['clock']['start_time']}"
            )
        if not planning.is_end_of_day(str(h.get("end")), planning.day_start(start)):
            problems.append(f"{scid} v1: horizon.end {h.get('end')} is not the end of that day")
        # Published when mission-planning has started, which the clock doesn't wait for: a
        # few simulated seconds after the scenario start (test-cases.md §1's 2 s tolerance is
        # for events at a scheduled time, not for startup).
        t = simtime.parse(str((rec.value or {}).get("time")))
        if not timedelta(0) <= t - start <= FIRST_PUBLISH_WITHIN:
            problems.append(
                f"{scid} v1: published at {(rec.value or {}).get('time')}, not within "
                f"{FIRST_PUBLISH_WITHIN.total_seconds():.0f} s (simulated) of the scenario start"
            )
    assert not problems, "\n".join(problems)

    planned = planning.schedule(
        planning.visibilities(scenario),
        planning.sites_of(scenario),
        float(scenario["planning"]["turnaround_s"]),
        str(scenario["planning"]["contact_type"]),
    )
    expected = {
        (p.scid, p.antenna, p.aos, p.los, p.contact_type)
        for scid, rec in first.items()
        for p in planning.in_horizon(
            [q for q in planned if q.scid == scid],
            start,
            simtime.parse(str(rec.data["horizon"]["end"])),
        )
    }
    got = {
        (
            scid,
            str(c.get("antenna")),
            simtime.parse(str(c["aos"])),
            simtime.parse(str(c["los"])),
            str(c.get("contact_type")),
        )
        for scid, rec in first.items()
        for c in rec.data.get("contacts", [])
    }
    missing = sorted(expected - got)
    extra = sorted(got - expected)
    lines = [f"missing: {m}" for m in missing[:20]] + [f"not expected: {x}" for x in extra[:20]]
    assert not lines, (
        f"first schedule differs from §6.1's rule applied to the visibilities "
        f"({len(missing)} missing, {len(extra)} not expected):\n" + "\n".join(lines)
    )


@pytest.mark.spec("design §6.1")
@pytest.mark.skipif(not planning.IDENTITY, reason="numbered contact IDs (PASSPLAN_CONTACT_IDS)")
def test_spec_contact_ids_are_derived_from_the_visibility(
    scenario: dict[str, Any], schedules: dict[str, list[kafka.Record]]
) -> None:
    """Every contact of Mission Planning's schedules has, where it first appears, the ID §6.1
    derives for its visibility: `c-` + the first 16 hex of SHA-256 over
    `<scenario>|<scid>|<site>|<visibility AOS>`; no ID twice in one schedule, nor for two
    spacecraft. (A later version may move a contact under the same ID, so only the first
    appearance is derived.) [assumed: `<scenario>` is the scenario's name, `default`, and the
    visibility AOS is the contact's AOS, as §6.1's rule doesn't trim it]"""
    site_of = {a: site for site, ants in planning.sites_of(scenario).items() for a in ants}
    owner: dict[str, str] = {}
    problems: list[str] = []
    for scid, recs in schedules.items():
        for rec in sorted(recs, key=lambda r: int(r.data.get("schedule_version") or 0)):
            where = f"{scid} v{rec.data.get('schedule_version')}"
            cids = [str(c.get("contact_id")) for c in rec.data.get("contacts") or []]
            problems += [f"{where}: {x} twice" for x, n in Counter(cids).items() if n > 1]
            for c in rec.data.get("contacts") or []:
                cid = str(c.get("contact_id"))
                if cid in owner:
                    if owner[cid] != scid:
                        problems.append(f"{where}: {cid} is {owner[cid]}'s too")
                    continue
                owner[cid] = scid
                site = site_of.get(str(c.get("antenna")))
                if site is None:
                    continue  # reported by the well-formed check
                want = planning.derived_contact_id(
                    "default", scid, site, simtime.parse(str(c.get("aos")))
                )
                if cid != want:
                    problems.append(
                        f"{where} {c.get('antenna')} {c.get('aos')}: {cid}, derived {want}"
                    )
    assert not problems, "\n".join(problems[:50])


ACT_ID = re.compile(r"^act-(?P<scid>[A-Za-z0-9._]+)-\d{4}$")
SPC_LOAD_ID = re.compile(r"^spc-load-(?P<scid>[A-Za-z0-9._]+)-(?P<date>\d{4}-\d{2}-\d{2})$")


@pytest.mark.spec("design §6.1")
def test_spec_mission_planning_activity_ids_and_scenario_activities(
    scenario: dict[str, Any], stack_ready: None
) -> None:
    """Every `activity.add` Mission Planning published (the tests' own `zz-test-*` stand-ins
    excepted) is a daily load `spc-load-<scid>-<yyyy-mm-dd>` or a scenario activity
    `act-<scid>-<nnnn>`, each issued once; every scenario activity whose time has come was
    published with its procedure and arguments."""
    adds = [
        r
        for r in kafka.read_topic(names.MP_ACTIVITY_TOPIC)
        if r.type == names.MP_ACTIVITY_ADD
        and not str(r.data.get("activity_id", "")).startswith(content.TEST_PREFIX)
    ]
    problems: list[str] = []
    ids = Counter(str(r.data.get("activity_id")) for r in adds)
    problems += [f"{i} was issued {n} times" for i, n in ids.items() if n > 1]
    for r in adds:
        aid = str(r.data.get("activity_id"))
        scid = r.key
        problems += kafka.envelope_problems(
            r,
            type_=names.MP_ACTIVITY_ADD,
            source=names.MISSION_PLANNING,
            key=str(scid),
            subject=str(scid),
        )
        m = SPC_LOAD_ID.match(aid) or ACT_ID.match(aid)
        if not m or m.group("scid") != scid or r.data.get("scid") != scid:
            problems.append(
                f"activity ID {aid!r} on key {scid} is neither spc-load-<scid>-<date> "
                f"nor act-<scid>-<nnnn>"
            )
    now = simtime.now()
    for extra in scenario.get("activities") or []:
        if simtime.parse(str(extra["at"])) > now:
            continue
        match = [
            r
            for r in adds
            if ACT_ID.match(str(r.data.get("activity_id")))
            and r.key == str(extra["scid"])
            and r.data.get("procedure_id") == extra["procedure_id"]
            and r.data.get("arguments") == (extra.get("arguments") or {})
        ]
        if len(match) != 1:
            problems.append(f"scenario activity {extra}: {len(match)} matching activity.add events")
    assert not problems, "\n".join(problems[:60])


RESTART_QUIET_S = 10.0  # real, watched after mission-planning is ready again


@pytest.mark.spec("design §6.1")
@pytest.mark.destructive
def test_spec_restart_does_not_publish_the_current_cycle_again(stack_ready: None) -> None:
    """design.md §6.1: after a restart Mission Planning doesn't publish again what it already
    published for the current cycle. Restarts mission-planning (stop, start) and then
    watches its topics for 10 s once it is ready.

    The clock keeps running, so a cycle or scenario activity whose time comes during the
    restart may be published, and is allowed: a republish is a schedule for a horizon that
    already had one, or an `activity.add` with an `activity_id` already issued."""
    published_horizons = {
        (scid, str((r.data.get("horizon") or {}).get("start")))
        for scid, recs in planning.schedule_events().items()
        for r in recs
    }
    issued = {
        str(r.data.get("activity_id"))
        for r in kafka.read_topic(names.MP_ACTIVITY_TOPIC)
        if r.type == names.MP_ACTIVITY_ADD
    }
    assert published_horizons, "no schedule on the topic before the restart"
    with kafka.Tap(names.SCHEDULE_TOPIC, names.MP_ACTIVITY_TOPIC) as tap:
        try:
            compose.stop(names.MISSION_PLANNING)
        finally:
            compose.start(names.MISSION_PLANNING)
        statuses = web.wait_until_ready([names.MISSION_PLANNING], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"mission-planning not ready again: {statuses}"
        time.sleep(RESTART_QUIET_S)
        again = [
            r
            for r in tap.records(lambda r: True)
            if (
                r.type == names.SCHEDULE_UPDATE
                and (r.key, str((r.data.get("horizon") or {}).get("start"))) in published_horizons
            )
            or (r.type == names.MP_ACTIVITY_ADD and str(r.data.get("activity_id")) in issued)
        ]
    assert not again, "published again after a restart:\n" + "\n".join(
        f"{r.describe()} {r.data.get('activity_id') or r.data.get('schedule_version')}"
        for r in again
    )
