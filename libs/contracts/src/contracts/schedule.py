"""Contact schedules and SPC load files (design.md §6.1).

- ``mission-planning.contact-schedule.update.v1`` (key SCID): a snapshot of every contact
  still to come in its horizon; it replaces the previous one (BD-08).
- Load files ``/data/loads/<scid>/<yyyy-mm-dd>.json`` (BD-37): the day's on-board schedule,
  transmitter on at AOS and off at LOS. The ``spc-load`` activity names the file.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field, model_validator

from contracts.catalog import ContactType
from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload


class Horizon(Payload):
    """The period a schedule covers."""

    start: Timestamp
    end: Timestamp

    @model_validator(mode="after")
    def _ordered(self) -> Horizon:
        if self.end < self.start:
            raise ValueError("horizon end is before its start")
        return self


class ScheduledContact(Payload):
    """One contact: Mission Planning's booking of an antenna over a visibility."""

    contact_id: ContactId
    antenna: Id
    aos: Timestamp
    los: Timestamp
    contact_type: ContactType

    @model_validator(mode="after")
    def _ordered(self) -> ScheduledContact:
        if self.los <= self.aos:
            raise ValueError("los must be after aos")
        return self


class ContactScheduleUpdate(Payload):
    """``mission-planning.contact-schedule.update.v1``. Contacts in order of AOS."""

    scid: Id
    schedule_version: int = Field(ge=1)
    horizon: Horizon
    contacts: list[ScheduledContact]


class LoadContact(Payload):
    """A contact in a load file: the spacecraft turns its transmitter on at AOS, off at LOS."""

    contact_id: ContactId
    antenna: Id
    aos: Timestamp
    los: Timestamp


class LoadFile(Payload):
    """An SPC load file: the on-board schedule of one spacecraft for one day (BD-36, BD-37).

    The day runs 00:00:00Z to 23:59:59Z; ``contacts`` are those whose AOS falls in it, in
    order of AOS (design.md §6.1). Written to ``/data/loads/<scid>/<yyyy-mm-dd>.json``.
    """

    scid: Id
    load_date: date
    schedule_version: int = Field(ge=1)
    contacts: list[LoadContact]
