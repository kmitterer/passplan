"""Links and signals from the contact schedules (design.md §6.5).

Pure: no I/O, simulated time is passed in. A spacecraft's link is up while the time is in
[AOS, LOS) of one of its contacts in the latest snapshot. Signals follow the same contacts:
acquired at AOS (at once if the contact is learned between AOS and LOS, carrying the time
it was learned), lost at LOS (at once if a newer snapshot drops the contact while acquired,
carrying the time the drop was learned; design.md §6.6). Each contact is acquired at
most once and lost at most once; the records that say so are kept by the caller.

Faults on demand (design.md §6.7) narrow a contact's link window: ``late-aos`` starts it
later, ``drop-early`` ends it before LOS, ``no-link`` leaves it empty, and the signals follow
the window. A fault posted while the contact is already acquired cannot undo the
acquisition: ``late-aos`` then has no effect, and ``no-link`` or a ``drop-early`` whose time
has passed take the link down at once (``signal.lose`` carries the time the fault was
posted). Once a contact is lost its link stays down, even if the faults are cleared.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from contracts import ContactScheduleUpdate
from contracts.fields import format_time, parse_time
from contracts.schedule import ScheduledContact

SignalKind = Literal["acquire", "lose"]
LinkFaultKind = Literal["no-link", "drop-early", "late-aos"]
KEEP_LOST = timedelta(hours=1)


@dataclass
class SignalRecord:
    """What was published for one contact."""

    scid: str
    contact_id: str
    antenna: str
    aos: datetime
    los: datetime
    acquired_at: datetime | None = None
    lost_at: datetime | None = None

    @property
    def acquired(self) -> bool:
        """Acquired and not yet lost."""
        return self.acquired_at is not None and self.lost_at is None

    def to_record(self) -> dict[str, str]:
        def time(value: datetime | None) -> str:
            return json.dumps(None if value is None else format_time(value))

        return {
            "scid": json.dumps(self.scid),
            "contact_id": json.dumps(self.contact_id),
            "antenna": json.dumps(self.antenna),
            "aos": time(self.aos),
            "los": time(self.los),
            "acquired_at": time(self.acquired_at),
            "lost_at": time(self.lost_at),
        }

    @classmethod
    def from_record(cls, record: dict[str, str]) -> SignalRecord:
        data = {key: json.loads(value) for key, value in record.items()}

        def time(key: str) -> datetime | None:
            value = data.get(key)
            return None if value is None else parse_time(value)

        return cls(
            scid=data["scid"],
            contact_id=data["contact_id"],
            antenna=data["antenna"],
            aos=parse_time(data["aos"]),
            los=parse_time(data["los"]),
            acquired_at=time("acquired_at"),
            lost_at=time("lost_at"),
        )


@dataclass(frozen=True)
class Signal:
    """A signal to publish now, and the record to save first."""

    kind: SignalKind
    record: SignalRecord


@dataclass(frozen=True)
class LinkFault:
    """A fault on one contact's link (design.md §6.7)."""

    fault_id: str
    kind: LinkFaultKind
    posted_at: datetime
    """The simulated time it was accepted."""
    seconds: float = 0.0
    """``late-aos``: after AOS; ``drop-early``: before LOS."""


@dataclass
class ContactFaults:
    """The faults on one contact, at most one of each kind (a newer replaces an older)."""

    by_kind: dict[str, LinkFault] = field(default_factory=dict)


class Links:
    """The latest snapshot per spacecraft and the signal records."""

    def __init__(self) -> None:
        self.schedules: dict[str, ContactScheduleUpdate] = {}
        self.records: dict[str, SignalRecord] = {}
        self.learned: dict[str, dict[str, datetime]] = {}
        """Per SCID, when ground learned of each contact (a late acquire carries it)."""
        self.dropped: dict[str, datetime] = {}
        """When ground learned that an acquired contact was dropped (its lose carries it)."""
        self.faults: dict[tuple[str, str], ContactFaults] = {}
        """Faults on demand by (SCID, contact ID); in memory only."""

    def apply(self, update: ContactScheduleUpdate, learned_at: datetime) -> bool:
        """Use ``update`` as the spacecraft's snapshot unless an older version; whether used.

        ``learned_at`` is the simulated time ground received it.
        """
        current = self.schedules.get(update.scid)
        if current is not None and update.schedule_version < current.schedule_version:
            return False
        self.schedules[update.scid] = update
        present = {contact.contact_id for contact in update.contacts}
        known = self.learned.get(update.scid, {})
        self.learned[update.scid] = {cid: known.get(cid, learned_at) for cid in present}
        for record in self.records.values():
            if record.scid == update.scid and record.acquired and record.contact_id not in present:
                self.dropped.setdefault(record.contact_id, learned_at)
        return True

    def link(self, scid: str, at: datetime) -> ScheduledContact | None:
        """The contact whose link window holds ``at``, or ``None``: no link."""
        schedule = self.schedules.get(scid)
        if schedule is None:
            return None
        for contact in schedule.contacts:
            start, end = self.window(scid, contact)
            if start <= at < end:
                return contact
        return None

    def window(self, scid: str, contact: ScheduledContact) -> tuple[datetime, datetime]:
        """The contact's link window [start, end): [AOS, LOS) narrowed by its faults and
        ended by its ``signal.lose``. Empty when start >= end."""
        start, end = contact.aos, contact.los
        record = self.records.get(contact.contact_id)
        faults = self.faults.get((scid, contact.contact_id))
        if faults is not None:
            acquired_at = record.acquired_at if record is not None else None
            for fault in faults.by_kind.values():
                # Posted while acquired: the link is up and stays up until the fault's end.
                up = acquired_at is not None and acquired_at <= fault.posted_at
                match fault.kind:
                    case "late-aos":
                        if not up:
                            start = max(start, contact.aos + timedelta(seconds=fault.seconds))
                    case "drop-early":
                        drop = contact.los - timedelta(seconds=fault.seconds)
                        end = min(end, max(drop, fault.posted_at) if up else drop)
                    case "no-link":
                        end = min(end, fault.posted_at if up else contact.aos)
        if record is not None and record.lost_at is not None:
            end = min(end, record.lost_at)
        return start, end

    def add_fault(self, scid: str, contact_id: str, fault: LinkFault) -> None:
        """Keep ``fault`` for the contact; it replaces an older fault of its kind."""
        self.faults.setdefault((scid, contact_id), ContactFaults()).by_kind[fault.kind] = fault
        self._relearn(scid, contact_id, fault.posted_at)

    def clear_faults(self, now: datetime) -> int:
        """Drop every fault; how many there were. A contact under way that wasn't acquired
        because of them is acquired now, carrying ``now``."""
        count = sum(len(faults.by_kind) for faults in self.faults.values())
        for scid, contact_id in self.faults:
            self._relearn(scid, contact_id, now)
        self.faults.clear()
        return count

    def _relearn(self, scid: str, contact_id: str, now: datetime) -> None:
        """A contact not yet acquired is acquired no earlier than ``now``."""
        learned = self.learned.get(scid, {})
        if contact_id in learned and contact_id not in self.records:
            learned[contact_id] = max(learned[contact_id], now)

    def links(self, at: datetime) -> list[tuple[str, ScheduledContact]]:
        """Every link up at ``at``, by SCID."""
        up = []
        for scid in sorted(self.schedules):
            contact = self.link(scid, at)
            if contact is not None:
                up.append((scid, contact))
        return up

    def current_contacts(self, at: datetime) -> list[str]:
        """IDs of contacts whose [AOS, LOS) holds ``at`` (their records are needed)."""
        return [contact.contact_id for _, contact in self.links(at)]

    def signals(self, now: datetime) -> list[Signal]:
        """The signals due at ``now``; the records are updated (the caller saves them)."""
        self._prune(now)
        due: list[Signal] = []
        for record in self.records.values():
            if not record.acquired:
                continue
            contact = self._contact(record.scid, record.contact_id)
            if contact is None:
                record.lost_at = self.dropped.pop(record.contact_id, now)
            elif now >= (end := self.window(record.scid, contact)[1]):
                record.lost_at = end
            else:
                continue
            due.append(Signal("lose", record))
        for scid, contact in self.links(now):
            if contact.contact_id in self.records:
                continue  # acquired before (or lost): never twice
            start = self.window(scid, contact)[0]
            record = SignalRecord(
                scid=scid,
                contact_id=contact.contact_id,
                antenna=contact.antenna,
                aos=contact.aos,
                los=contact.los,
                acquired_at=max(start, self.learned[scid].get(contact.contact_id, now)),
            )
            self.records[contact.contact_id] = record
            due.append(Signal("acquire", record))
        return due

    def next_due(self, now: datetime) -> datetime | None:
        """When the next signal falls due on its own: an AOS ahead, or an acquired LOS."""
        times: list[datetime] = []
        for record in self.records.values():
            if record.acquired:
                contact = self._contact(record.scid, record.contact_id)
                times.append(self.window(record.scid, contact)[1] if contact is not None else now)
        for scid, schedule in self.schedules.items():
            for contact in schedule.contacts:
                if contact.los <= now or contact.contact_id in self.records:
                    continue
                start, end = self.window(scid, contact)
                if start < end and end > now:
                    times.append(max(start, now))
                if contact.aos > now and (scid, contact.contact_id) not in self.faults:
                    break  # contacts are in order of AOS; a later one can't start sooner
        return min(times, default=None)

    def _prune(self, now: datetime) -> None:
        """Forget lost contacts an hour after their LOS (Redis keeps them as long)."""
        for contact_id, record in list(self.records.items()):
            if record.lost_at is not None and now >= record.los + KEEP_LOST:
                del self.records[contact_id]

    def _contact(self, scid: str, contact_id: str) -> ScheduledContact | None:
        schedule = self.schedules.get(scid)
        if schedule is None:
            return None
        for contact in schedule.contacts:
            if contact.contact_id == contact_id:
                return contact
        return None
