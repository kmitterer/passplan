"""``passplan.forecast.update.v1``: one spacecraft's forecast (REQ-055, REQ-056, BD-76).

A prediction, never a result: it has a topic of its own, ``passplan.forecast.v1``
(compacted, keyed by SCID), and each event replaces the one before. For each future contact,
and for what is left of an active one, the template activities and the dynamic activities
projected into the dynamic window, with projected start and end, or why an activity won't
fit.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from contracts.catalog import Scope
from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload
from contracts.tasks import REASON_MAX_LENGTH, TaskKind

ApprovalNeed = Literal["required", "granted", "denied"]
"""A hazardous activity's approval as far as passplan-executive knows it."""


class ForecastActivity(Payload):
    """One activity of a forecast contact: projected times, or ``reason`` it won't run."""

    activity_id: Id
    kind: TaskKind
    procedure_id: Id
    projected_start: Timestamp | None = None
    projected_end: Timestamp | None = None
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)
    """Why the activity won't fit or won't start; then there are no projected times."""
    running: bool = False
    """The activity's task is running now (an active contact); its end is projected."""
    scope: Scope | None = None
    """Where its procedure acts (REQ-050); left out if the procedure doesn't exist."""
    hazardous: bool = False
    approval: ApprovalNeed | None = None
    """Only for a hazardous activity."""


class ForecastContact(Payload):
    """One upcoming or active contact of the forecast."""

    contact_id: ContactId
    contact_execution_id: Id
    state: Literal["scheduled", "active"]
    aos: Timestamp
    los: Timestamp
    dynamic_window_start: Timestamp | None = None
    dynamic_window_end: Timestamp | None = None
    activities: list[ForecastActivity]


class ForecastUpdate(Payload):
    """``passplan.forecast.update.v1``: the spacecraft's whole forecast, contacts by AOS.

    ``truncated`` is set when there were more future contacts than the forecast carries.
    """

    scid: Id
    computed_at: Timestamp
    """Simulated time of the computation."""
    schedule_version: int | None = None
    list_version: int | None = None
    contacts: list[ForecastContact]
    truncated: bool = False
