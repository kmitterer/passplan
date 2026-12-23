"""Scheduling, snapshots, load files and the daily cycle (design.md §6.1, REQ-703)."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path

import pytest
from contracts import Horizon
from mission_planning import planning
from mission_planning.scenario import (
    Planning,
    Scenario,
    ScenarioClock,
    ScenarioError,
    Site,
    Spacecraft,
    Visibility,
    load_scenario,
    parse_visibilities,
)

pytestmark = pytest.mark.req("REQ-703")

REPO = Path(__file__).resolve().parents[4]
T0 = datetime(2027, 1, 4, tzinfo=UTC)
ANTENNAS = {"svalbard": ["SVB-1", "SVB-2"], "fairbanks": ["FBK-1"]}


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def vis(
    scid: str, site: str, aos: float, los: float, contact_type: str | None = None
) -> Visibility:
    return Visibility(scid, site, at(aos), at(los), contact_type)


def run(visibilities: list[Visibility], turnaround_s: float = 240) -> list[planning.Contact]:
    return planning.schedule(
        visibilities,
        ANTENNAS,
        scenario="unit",
        scids=["101", "102", "103", "104"],
        turnaround_s=turnaround_s,
        default_contact_type="nominal",
    )


def test_first_free_antenna_with_turnaround() -> None:
    contacts = run(
        [
            vis("101", "svalbard", 0, 10),
            vis("102", "svalbard", 13, 20),  # SVB-1 busy until 14: SVB-2
            vis("103", "svalbard", 14, 22),  # SVB-1 free exactly at 14
            vis("104", "svalbard", 15, 25),  # both busy: left out
        ]
    )
    assert [(c.scid, c.antenna) for c in contacts] == [
        ("101", "SVB-1"),
        ("102", "SVB-2"),
        ("103", "SVB-1"),
    ]


def test_no_turnaround_means_back_to_back() -> None:
    contacts = run([vis("101", "fairbanks", 0, 10), vis("102", "fairbanks", 10, 20)], 0)
    assert len(contacts) == 2


def test_a_spacecraft_never_has_overlapping_contacts() -> None:
    contacts = run(
        [
            vis("101", "svalbard", 0, 10),
            vis("101", "fairbanks", 9, 15),  # LOS1 > AOS2: left out
            vis("101", "fairbanks", 10, 16),  # LOS1 == AOS2: kept
        ]
    )
    assert [(c.site, c.aos) for c in contacts] == [("svalbard", at(0)), ("fairbanks", at(10))]


def test_unknown_spacecraft_and_sites_are_skipped() -> None:
    assert run([vis("999", "svalbard", 0, 10), vis("101", "moon", 0, 10)]) == []


def cid(scid: str, site: str, aos: float, scenario: str = "unit") -> str:
    return planning.contact_id(scenario, scid, site, at(aos))


@pytest.mark.req("REQ-065")
def test_contact_ids_are_derived_from_scenario_scid_site_and_aos() -> None:
    contacts = run(
        [
            vis("101", "svalbard", 0, 10),
            vis("102", "svalbard", 1, 9),
            vis("101", "fairbanks", 5, 12),  # overlaps: left out
            vis("101", "svalbard", 100, 110),
        ]
    )
    assert [c.contact_id for c in contacts] == [
        cid("101", "svalbard", 0),
        cid("102", "svalbard", 1),
        cid("101", "svalbard", 100),
    ]
    # the documented derivation (design.md §6.1)
    assert (
        cid("101", "svalbard", 0)
        == "c-" + hashlib.sha256(b"unit|101|svalbard|2027-01-04T00:00:00.000Z").hexdigest()[:16]
    )
    assert all(re.fullmatch(r"c-[0-9a-f]{16}", c.contact_id) for c in contacts)
    assert len({cid("101", "svalbard", 0, s) for s in ("unit", "other")}) == 2


@pytest.mark.req("REQ-065")
def test_leaving_one_contact_out_changes_no_other_id() -> None:
    every = run([vis("101", "svalbard", 0, 10), vis("101", "svalbard", 100, 110)])
    fewer = run([vis("101", "svalbard", 100, 110)])
    assert fewer[0].contact_id == every[1].contact_id


@pytest.mark.req("REQ-065")
def test_two_visibilities_with_the_same_id_are_a_scenario_error() -> None:
    with pytest.raises(ScenarioError, match="contact ID c-"):
        run([vis("101", "svalbard", 0, 10), vis("101", "svalbard", 0, 12)])


def test_contact_type_from_the_row_or_the_default() -> None:
    contacts = run(
        [vis("101", "svalbard", 0, 10, "blind-acquisition"), vis("102", "fairbanks", 0, 9)]
    )
    assert [c.contact_type for c in contacts] == ["blind-acquisition", "nominal"]


def test_scheduling_is_deterministic_whatever_the_input_order() -> None:
    _, visibilities = load_scenario(REPO / "content", "default")
    forward = run_default(visibilities)
    backward = run_default(list(reversed(visibilities)))
    assert forward == backward


def run_default(visibilities: list[Visibility]) -> list[planning.Contact]:
    scenario, _ = load_scenario(REPO / "content", "default")
    return planning.plan(scenario, visibilities).contacts


def test_default_scenario_contacts() -> None:
    scenario, visibilities = load_scenario(REPO / "content", "default")
    contacts = planning.plan(scenario, visibilities).contacts
    assert {c.scid for c in contacts} == {str(n) for n in range(101, 113)}
    by_antenna: dict[str, list[planning.Contact]] = {}
    for contact in contacts:
        by_antenna.setdefault(contact.antenna, []).append(contact)
    for booked in by_antenna.values():
        for first, second in pairwise(booked):
            assert second.aos >= first.los + timedelta(seconds=240)
    by_scid: dict[str, list[planning.Contact]] = {}
    for contact in contacts:
        by_scid.setdefault(contact.scid, []).append(contact)
    for own in by_scid.values():
        for first, second in pairwise(own):
            assert second.aos >= first.los
        assert [c.contact_id for c in own] == [
            planning.contact_id("default", c.scid, c.site, c.aos) for c in own
        ]
    assert len({c.contact_id for c in contacts}) == len(contacts)


def test_ids_are_stable_across_schedule_versions() -> None:
    scenario, visibilities = load_scenario(REPO / "content", "default")
    p = planning.plan(scenario, visibilities)
    steps = [s for s in p.steps if isinstance(s, planning.ScheduleStep)]
    seen: dict[tuple[str, datetime], str] = {}
    for step in steps:
        update = planning.snapshot(p.contacts, "101", step.horizon, step.version)
        for c in update.contacts:
            assert seen.setdefault((c.antenna, c.aos), c.contact_id) == c.contact_id


# ---------------------------------------------------------------------- snapshots and loads


def test_snapshot_includes_a_contact_in_progress() -> None:
    contacts = run(
        [
            vis("101", "svalbard", 0, 10),
            vis("101", "svalbard", 715, 725),  # in progress at 12:00
            vis("101", "svalbard", 800, 810),
            vis("101", "svalbard", 2880, 2890),  # after the horizon
        ]
    )
    horizon = Horizon(start=at(720), end=at(2160))
    update = planning.snapshot(contacts, "101", horizon, 2)
    assert [c.contact_id for c in update.contacts] == [
        cid("101", "svalbard", 715),
        cid("101", "svalbard", 800),
    ]
    assert update.schedule_version == 2


def test_an_empty_snapshot_is_a_schedule() -> None:
    update = planning.snapshot([], "101", Horizon(start=at(0), end=at(10)), 1)
    assert update.contacts == []


def test_load_file_holds_the_days_contacts() -> None:
    contacts = run([vis("101", "svalbard", 1430, 1445), vis("101", "svalbard", 1500, 1510)])
    load = planning.load_file(contacts, "101", date(2027, 1, 5), 2)
    assert load.to_wire() == {
        "scid": "101",
        "load_date": "2027-01-05",
        "schedule_version": 2,
        "contacts": [
            {
                "contact_id": cid("101", "svalbard", 1500),
                "antenna": "SVB-1",
                "aos": "2027-01-05T01:00:00.000Z",
                "los": "2027-01-05T01:10:00.000Z",
            }
        ],
    }


def test_spc_load_activity() -> None:
    add = planning.spc_load("101", date(2027, 1, 5), 2, "/data/loads/101/2027-01-05.json")
    assert add.to_wire() == {
        "scid": "101",
        "activity_id": "spc-load-101-2027-01-05",
        "procedure_id": "spc-load",
        "arguments": {
            "loadfile": "/data/loads/101/2027-01-05.json",
            "load_date": "2027-01-05",
            "schedule_version": 2,
        },
    }


# ---------------------------------------------------------------------- the cycle


def scenario(start: datetime = T0, activities: list[dict[str, object]] | None = None) -> Scenario:
    return Scenario(
        scenario="t",
        clock=ScenarioClock(start_time=start),
        spacecraft=[Spacecraft(scid="101"), Spacecraft(scid="102")],
        sites=[Site(site="svalbard", antennas=["SVB-1"])],
        visibilities="x.csv",
        planning=Planning(daily_at=time(12), turnaround_s=240, contact_type="nominal"),
        activities=activities or [],  # type: ignore[arg-type]
    )


def test_cycle_steps() -> None:
    contacts = run(
        [vis("101", "svalbard", 0, 10), vis("101", "svalbard", 2 * 1440 + 60, 2 * 1440 + 70)]
    )
    steps = planning.cycle(scenario(), contacts)
    assert [
        (s.at, s.version, s.horizon.end, s.load_day)
        for s in steps
        if isinstance(s, planning.ScheduleStep)
    ] == [
        (T0, 1, at(1440), None),
        (at(720), 2, at(2880), date(2027, 1, 5)),
        (at(1440 + 720), 3, at(4320), date(2027, 1, 6)),
    ]


def test_cycle_starting_after_daily_at() -> None:
    start = at(13 * 60)
    contacts = run([vis("101", "svalbard", 1500, 1510)])
    steps = planning.cycle(scenario(start), contacts)
    assert [(s.at, s.load_day) for s in steps] == [(start, None)]


def test_scenario_activities_are_numbered_per_spacecraft() -> None:
    activities = [
        {"at": at(30), "scid": "102", "procedure_id": "dump-storage"},
        {"at": at(20), "scid": "101", "procedure_id": "set-heater", "arguments": {"state": "on"}},
        {"at": at(40), "scid": "101", "procedure_id": "dump-storage"},
    ]
    steps = planning.cycle(scenario(activities=activities), [])
    adds = [s.activity for s in steps if isinstance(s, planning.ActivityStep)]
    assert [(a.scid, a.activity_id) for a in adds] == [
        ("101", "act-101-0001"),
        ("102", "act-102-0001"),
        ("101", "act-101-0002"),
    ]


# ---------------------------------------------------------------------- files


def test_visibility_file_parsing() -> None:
    rows = parse_visibilities(
        "scid,site,aos,los,contact_type\n"
        "101,svalbard,2027-01-04T00:00:00.000Z,2027-01-04T00:08:00.000Z,\n"
        "\n"
        "102,fairbanks,2027-01-04T01:00:00Z,2027-01-04T01:08:00Z,blind-acquisition\n"
    )
    assert [(r.scid, r.contact_type) for r in rows] == [("101", None), ("102", "blind-acquisition")]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "a,b,c,d\n",
        "scid,site,aos,los\n101,svalbard,not-a-time,2027-01-04T00:08:00Z\n",
        "scid,site,aos,los\n101,svalbard,2027-01-04T00:08:00Z,2027-01-04T00:00:00Z\n",
        "scid,site,aos,los\n101,svalbard\n",
        "scid,site,aos,los,contact_type\n101,s,2027-01-04T00:00:00Z,2027-01-04T00:08:00Z,Bad_Type\n",
    ],
)
def test_bad_visibility_files_are_refused(text: str) -> None:
    with pytest.raises(ScenarioError):
        parse_visibilities(text)


def test_default_scenario_loads() -> None:
    scenario_, visibilities = load_scenario(REPO / "content", "default")
    assert scenario_.scids == [str(n) for n in range(101, 113)]
    assert scenario_.planning.daily_at == time(12)
    assert len(visibilities) > 500


def test_missing_scenario_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError):
        load_scenario(tmp_path, "nope")
