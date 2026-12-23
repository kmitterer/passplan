"""Spacecraft state and ground signals (design.md §6.3, §6.5; event-catalog.md §2.1).

- ``command-control.spacecraft-state.report.v1`` (key SCID, compacted): the telemetry of one
  frame, decoded. Constraints look names up in ``values``.
- ``ground.signal.acquire.v1`` / ``ground.signal.lose.v1`` (key SCID): ground's actual AOS
  and LOS of a contact. Informational for passplan-executive (BD-30).
"""

from __future__ import annotations

from pydantic import Field

from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload
from contracts.rf import TelemetryName, TelemetryValue

STATE_FIELDS = ("tx_state", "battery_soc", "storage_used_pct", "schedule_version")
"""The values a report carries as fields of their own, as well as in ``values``."""


class SpacecraftStateReport(Payload):
    """``command-control.spacecraft-state.report.v1``: decoded telemetry of one frame."""

    scid: Id
    sampled_at: Timestamp
    """The frame's simulated time."""
    tx_state: str
    battery_soc: float
    storage_used_pct: float
    schedule_version: int = Field(ge=0)
    values: dict[TelemetryName, TelemetryValue]


class ContactSignal(Payload):
    """``ground.signal.acquire.v1`` and ``ground.signal.lose.v1``."""

    scid: Id
    contact_id: ContactId
    antenna: Id
    time: Timestamp
    """Simulated time of the acquisition or loss."""
