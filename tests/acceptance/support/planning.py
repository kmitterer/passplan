"""Mission Planning's inputs and outputs (design.md §6.1): the scenario file, the visibility
CSV, and `mission-planning.contact-schedule.update.v1` events.

Schedules for the tests' own `zz-test-…` SCIDs (stand-in snapshots of the ground tests,
support/rf.py) are not Mission Planning's and are left out by `schedule_events`.

Open points in the spec, handled here so they are easy to find:
- "the end of that day" is accepted as either midnight of the next day or 23:59:59.999;
- the visibility CSV may or may not start with a header row `scid,site,aos,los[,contact_type]`.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from support import content, kafka, names, simtime

SCIDS = [str(n) for n in range(101, 113)]  # design.md §6.1: "101" to "112"
SITES = {  # design.md §6.1
    "svalbard": ["SVB-1", "SVB-2", "SVB-3"],
    "fairbanks": ["FBK-1", "FBK-2", "FBK-3"],
}
# ---- contact IDs (#28, REQ-065, BD-106; the one switch) ----
# Increment 8 makes a contact ID an identity: `c-` + 16 lowercase hex, the first 16 hex
# characters of SHA-256 over `<scenario>|<scid>|<site>|<visibility AOS, RFC 3339 Z ms>`,
# kept in every schedule version (design.md §2.4, §6.1, §6.9). Before it Mission Planning
# numbered them `C-<scid>-<nnnn>` per spacecraft in AOS order. #28 may be cut from the
# increment, so the form Mission Planning is checked against is chosen here, by
# PASSPLAN_CONTACT_IDS: `identity` (the default, increment 8) or `numbered` (before it).
# Stand-ins always use `new_contact_id()`, a random `c-<16 hex>`, valid under both
# contracts (the old generic ID pattern accepts it).
IDENTITY_ID = re.compile(r"^c-[0-9a-f]{16}$")
NUMBERED_ID = re.compile(r"^C-(?P<scid>[A-Za-z0-9._]+)-(?P<n>\d{4})$")
CONTACT_ID_FORM = os.environ.get("PASSPLAN_CONTACT_IDS", "identity").strip().lower()
if CONTACT_ID_FORM not in ("identity", "numbered"):
    raise ValueError(f"PASSPLAN_CONTACT_IDS={CONTACT_ID_FORM!r}: identity or numbered")
IDENTITY = CONTACT_ID_FORM == "identity"
CONTACT_ID = IDENTITY_ID if IDENTITY else NUMBERED_ID
CONTACT_ID_TEXT = "c-<16 hex>" if IDENTITY else "C-<scid>-<nnnn>"


def new_contact_id() -> str:
    """A stand-in contact ID: `c-` + 16 random lowercase hex (never one of the scenario's,
    which are derived)."""
    return "c-" + uuid.uuid4().hex[:16]


def derived_contact_id(scenario: str, scid: str, site: str, aos: datetime) -> str:
    """The ID Mission Planning derives for a visibility (design.md §6.1, BD-106)."""
    text = f"{scenario}|{scid}|{site}|{simtime.fmt(aos)}"
    return "c-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def contact_id_problems(cid: str, scid: str) -> list[str]:
    """Problems with a Mission Planning contact ID in the form chosen above."""
    m = CONTACT_ID.match(cid)
    if m is None:
        return [f"contact_id {cid!r} is not {CONTACT_ID_TEXT}"]
    if not IDENTITY and m.group("scid") != scid:
        return [f"contact_id {cid!r} is not C-{scid}-<nnnn>"]
    return []


def contact_number(cid: str) -> int | None:
    """The per-spacecraft number of a numbered ID; None for an identity."""
    m = NUMBERED_ID.match(cid)
    return int(m.group("n")) if m and not IDENTITY else None


TEMPLATES = {"nominal", "blind-acquisition"}  # design.md §6.2


@dataclass(frozen=True)
class Visibility:
    scid: str
    site: str
    aos: datetime
    los: datetime
    contact_type: str | None


def visibilities(scenario: dict[str, Any], name: str = "default") -> list[Visibility]:
    path = content.scenario_path(name).parent / str(scenario["visibilities"])
    return read_visibilities(path)


def read_visibilities(path: Path) -> list[Visibility]:
    out: list[Visibility] = []
    with path.open(newline="", encoding="utf-8") as f:
        for i, row in enumerate(csv.reader(f)):
            if not row or not "".join(row).strip() or row[0].strip().startswith("#"):
                continue
            if i == 0 and row[0].strip().lower() == "scid":
                continue
            cells = [c.strip() for c in row]
            out.append(
                Visibility(
                    scid=cells[0],
                    site=cells[1],
                    aos=simtime.parse(cells[2]),
                    los=simtime.parse(cells[3]),
                    contact_type=cells[4] if len(cells) > 4 and cells[4] else None,
                )
            )
    return out


@dataclass(frozen=True)
class Planned:
    scid: str
    antenna: str
    aos: datetime
    los: datetime
    contact_type: str


def schedule(
    vis: list[Visibility],
    sites: dict[str, list[str]],
    turnaround_s: float,
    default_type: str,
) -> list[Planned]:
    """design.md §6.1: visibilities in order of AOS (then SCID); each gets the first antenna
    at its site that is free with the turnaround time; one that would overlap the same
    spacecraft's previous contact (LOS1 > AOS2) or finds no antenna is left out.

    The whole file is scheduled in one pass: the rule only looks back, and contacts and
    their IDs stay the same in every later version, so a schedule's horizon is a window on
    this one pass (`in_horizon`)."""
    chosen: list[Planned] = []
    antenna_free: dict[str, datetime] = {}
    last_los: dict[str, datetime] = {}
    turnaround = timedelta(seconds=turnaround_s)
    for v in sorted(vis, key=lambda v: (v.aos, v.scid)):
        if v.scid in last_los and last_los[v.scid] > v.aos:
            continue
        for antenna in sites.get(v.site, []):
            busy_until = antenna_free.get(antenna)
            if busy_until is None or v.aos - busy_until >= turnaround:
                chosen.append(
                    Planned(v.scid, antenna, v.aos, v.los, v.contact_type or default_type)
                )
                antenna_free[antenna] = v.los
                last_los[v.scid] = v.los
                break
    return chosen


def in_horizon(contacts: list[Planned], start: datetime, end: datetime) -> list[Planned]:
    """design.md §6.1: a schedule lists every contact whose LOS is after the horizon start
    and whose AOS is before its end (a contact in progress at the start is included)."""
    return [c for c in contacts if c.los > start and c.aos < end]


def sites_of(scenario: dict[str, Any]) -> dict[str, list[str]]:
    return {s["site"]: list(s["antennas"]) for s in scenario.get("sites", [])}


def is_end_of_day(text: str, day_start: datetime) -> bool:
    t = simtime.parse(text)
    midnight = day_start + timedelta(days=1)
    return t in (midnight, midnight - timedelta(milliseconds=1))


def day_start(t: datetime) -> datetime:
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


def daily_time(scenario: dict[str, Any]) -> timedelta:
    h, m, s = (int(x) for x in str(scenario["planning"]["daily_at"]).split(":"))
    return timedelta(hours=h, minutes=m, seconds=s)


def is_test_scid(scid: str | None) -> bool:
    """The ground tests stand in for Mission Planning with schedules for SCIDs of their own,
    `zz-test-…`, outside the scenario (support/rf.py). They are not Mission Planning's."""
    return scid is not None and scid.startswith(content.TEST_PREFIX)


def schedule_events(
    records: list[kafka.Record] | None = None, include_test_scids: bool = False
) -> dict[str, list[kafka.Record]]:
    """Every schedule event now on the topic, by SCID, in schedule_version order. The tests'
    own stand-in schedules (`zz-test-…` SCIDs) are left out unless asked for."""
    if records is None:
        records = kafka.read_topic(names.SCHEDULE_TOPIC)
    by_scid: dict[str, list[kafka.Record]] = {}
    for rec in records:
        if rec.type == names.SCHEDULE_UPDATE and rec.key is not None:
            if is_test_scid(rec.key) and not include_test_scids:
                continue
            by_scid.setdefault(rec.key, []).append(rec)
    for recs in by_scid.values():
        recs.sort(key=lambda r: (r.data.get("schedule_version") or 0, r.offset))
    return by_scid
