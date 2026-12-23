"""Scheduling and the daily cycle, without I/O (design.md §6.1, BD-08, BD-36, BD-91).

- :func:`schedule` turns visibilities into contacts, deterministically: in order of AOS (then
  SCID, site, LOS), each gets the first antenna at its site that is free with the turnaround
  time; one that would overlap the same spacecraft's previous contact, or finds no antenna,
  is left out. A contact ID is ``c-`` and the first 16 hex digits of SHA-256 over
  ``<scenario>|<scid>|<site>|<visibility AOS>`` (REQ-065, BD-106): worked out once, the same
  in every schedule version, and independent of every other contact. Two visibilities
  with the same ID are a scenario error.
- :func:`cycle` lists what to do and when: the schedule at the scenario start, then every day
  at ``daily_at`` a schedule to the end of the next day, its load file and its ``spc-load``,
  plus the scenario's extra activities. Every step knows the ``schedule_version`` it
  publishes, so a restart can tell what was already done.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from contracts import (
    ActivityAdd,
    ContactScheduleUpdate,
    Horizon,
    LoadContact,
    LoadFile,
    ScheduledContact,
    format_time,
)

from mission_planning.scenario import Scenario, ScenarioActivity, ScenarioError, Visibility

SPC_LOAD = "spc-load"


@dataclass(frozen=True, slots=True)
class Contact:
    """A scheduled contact."""

    contact_id: str
    scid: str
    site: str
    antenna: str
    aos: datetime
    los: datetime
    contact_type: str

    def scheduled(self) -> ScheduledContact:
        return ScheduledContact(
            contact_id=self.contact_id,
            antenna=self.antenna,
            aos=self.aos,
            los=self.los,
            contact_type=self.contact_type,
        )


def contact_id(scenario: str, scid: str, site: str, aos: datetime) -> str:
    """A contact's ID (REQ-065, BD-106, design.md §6.1): ``c-`` and the first 16 lowercase
    hex digits of SHA-256 over ``<scenario>|<scid>|<site>|<AOS>`` (UTF-8, AOS in the §2.4
    time format)."""
    key = f"{scenario}|{scid}|{site}|{format_time(aos)}"
    return "c-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def schedule(
    visibilities: Iterable[Visibility],
    antennas: dict[str, Sequence[str]],
    *,
    scenario: str,
    scids: Iterable[str],
    turnaround_s: float,
    default_contact_type: str,
) -> list[Contact]:
    """Every contact of the scenario, in order of AOS (then SCID). ``ScenarioError`` if two
    visibilities would get the same contact ID."""
    known = set(scids)
    visibilities = list(visibilities)
    ids: dict[str, Visibility] = {}
    for visibility in visibilities:
        if visibility.scid not in known or visibility.site not in antennas:
            continue
        derived = contact_id(scenario, visibility.scid, visibility.site, visibility.aos)
        if derived in ids:
            raise ScenarioError(
                f"two visibilities give contact ID {derived} (scid {visibility.scid}, "
                f"site {visibility.site}, AOS {format_time(visibility.aos)})"
            )
        ids[derived] = visibility
    turnaround = timedelta(seconds=turnaround_s)
    antenna_free_at: dict[str, datetime] = {}
    last_los: dict[str, datetime] = {}
    chosen: list[tuple[Visibility, str]] = []
    for visibility in sorted(visibilities, key=lambda v: (v.aos, v.scid, v.site, v.los)):
        if visibility.scid not in known or visibility.site not in antennas:
            continue
        previous = last_los.get(visibility.scid)
        if previous is not None and previous > visibility.aos:
            continue  # LOS1 > AOS2: overlaps this spacecraft's previous contact
        for antenna in antennas[visibility.site]:
            free_at = antenna_free_at.get(antenna)
            if free_at is None or free_at <= visibility.aos:
                antenna_free_at[antenna] = visibility.los + turnaround
                last_los[visibility.scid] = visibility.los
                chosen.append((visibility, antenna))
                break
    contacts: list[Contact] = []
    for visibility, antenna in chosen:
        contacts.append(
            Contact(
                contact_id=contact_id(scenario, visibility.scid, visibility.site, visibility.aos),
                scid=visibility.scid,
                site=visibility.site,
                antenna=antenna,
                aos=visibility.aos,
                los=visibility.los,
                contact_type=visibility.contact_type or default_contact_type,
            )
        )
    return contacts


def snapshot(
    contacts: Iterable[Contact], scid: str, horizon: Horizon, version: int
) -> ContactScheduleUpdate:
    """The schedule: every contact with LOS after the horizon start and AOS before its end."""
    return ContactScheduleUpdate(
        scid=scid,
        schedule_version=version,
        horizon=horizon,
        contacts=[
            c.scheduled()
            for c in contacts
            if c.scid == scid and c.los > horizon.start and c.aos < horizon.end
        ],
    )


def load_file(contacts: Iterable[Contact], scid: str, day: date, version: int) -> LoadFile:
    """The day's load: this spacecraft's contacts with AOS on ``day`` (UTC)."""
    return LoadFile(
        scid=scid,
        load_date=day,
        schedule_version=version,
        contacts=[
            LoadContact(contact_id=c.contact_id, antenna=c.antenna, aos=c.aos, los=c.los)
            for c in contacts
            if c.scid == scid and c.aos.date() == day
        ],
    )


def spc_load_id(scid: str, day: date) -> str:
    return f"spc-load-{scid}-{day.isoformat()}"


def spc_load(scid: str, day: date, version: int, loadfile: str) -> ActivityAdd:
    """The ``spc-load`` activity for one day's load file."""
    return ActivityAdd(
        scid=scid,
        activity_id=spc_load_id(scid, day),
        procedure_id=SPC_LOAD,
        arguments={
            "loadfile": loadfile,
            "load_date": day.isoformat(),
            "schedule_version": version,
        },
    )


@dataclass(frozen=True, slots=True)
class ScheduleStep:
    """Publish every spacecraft's schedule for ``horizon``; with ``load_day``, its load too."""

    at: datetime
    version: int
    horizon: Horizon
    load_day: date | None
    kind: Literal["schedule"] = "schedule"


@dataclass(frozen=True, slots=True)
class ActivityStep:
    """Add one of the scenario's extra activities."""

    at: datetime
    activity: ActivityAdd
    kind: Literal["activity"] = "activity"


Step = ScheduleStep | ActivityStep


@dataclass(frozen=True, slots=True)
class Plan:
    """The scenario's contacts and its steps in time order."""

    contacts: list[Contact]
    steps: list[Step] = field(default_factory=list)


def _end_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)


def cycle(scenario: Scenario, contacts: Sequence[Contact]) -> list[Step]:
    """The steps of the scenario, in time order (ties: schedules before activities)."""
    start = scenario.clock.start_time
    steps: list[Step] = [
        ScheduleStep(
            at=start,
            version=1,
            horizon=Horizon(start=start, end=_end_of(start.date())),
            load_day=None,
        )
    ]
    if contacts:
        last_day = max(c.aos for c in contacts).date()
        version = 1
        day = start.date()
        while day < last_day:
            at = datetime.combine(day, scenario.planning.daily_at, tzinfo=UTC)
            next_day = day + timedelta(days=1)
            if at > start:
                version += 1
                steps.append(
                    ScheduleStep(
                        at=at,
                        version=version,
                        horizon=Horizon(start=at, end=_end_of(next_day)),
                        load_day=next_day,
                    )
                )
            day = next_day
    steps.extend(_activity_steps(scenario.activities))
    order = {"schedule": 0, "activity": 1}
    return sorted(steps, key=lambda s: (s.at, order[s.kind]))


def _activity_steps(activities: Sequence[ScenarioActivity]) -> list[ActivityStep]:
    numbers: dict[str, int] = defaultdict(int)
    steps: list[ActivityStep] = []
    for activity in activities:
        numbers[activity.scid] += 1
        steps.append(
            ActivityStep(
                at=activity.at,
                activity=ActivityAdd(
                    scid=activity.scid,
                    activity_id=f"act-{activity.scid}-{numbers[activity.scid]:04d}",
                    procedure_id=activity.procedure_id,
                    arguments=activity.arguments,
                ),
            )
        )
    return steps


def plan(scenario: Scenario, visibilities: Iterable[Visibility]) -> Plan:
    """Schedule the scenario and lay out its cycle."""
    contacts = schedule(
        visibilities,
        {site.site: site.antennas for site in scenario.sites},
        scenario=scenario.scenario,
        scids=scenario.scids,
        turnaround_s=scenario.planning.turnaround_s,
        default_contact_type=scenario.planning.contact_type,
    )
    return Plan(contacts=contacts, steps=cycle(scenario, contacts))
