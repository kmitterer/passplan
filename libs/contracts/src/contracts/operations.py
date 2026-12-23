"""Increment 6 payloads: hold and resume notices, approval requests, contact requests and
operator-action records (event-catalog.md §2.4, §2.5).

- ``passplan.contact.hold.v1`` / ``passplan.contact.resume.v1``: an operator's hold or resume
  of a contact execution was accepted (BD-21).
- ``passplan.approval.request.v1``: a hazardous activity of an upcoming contact needs an Ops
  Lead's approval by ``deadline``, its earliest start (REQ-023, design.md §4.5).
- ``passplan.contact.request.v1``: passplan-executive needs a contact, e.g. for a daily load
  at risk (REQ-045, BD-36), within ``window_start`` to ``window_end``.
- ``passplan.operator-action.record.v1``: one audit record per accepted operator request and
  spacecraft (REQ-063); a selection's records share ``selection_id``.

All are keyed by SCID.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from contracts.contacts import ContactExecutionRef
from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload
from contracts.tasks import REASON_MAX_LENGTH

OperatorActionKind = Literal[
    "contact.hold",
    "contact.resume",
    "activity.start",
    "activity.cancel",
    "prompt.respond",
    "approval.grant",
    "approval.deny",
    "passplan.pause",
    "passplan.resume",
    "dynamic-list-mode.set",
]
"""The ``action`` of an operator-action record (event-catalog.md §2.5)."""
ACTOR_MAX_LENGTH = 64


class ContactHoldNotice(ContactExecutionRef):
    """``passplan.contact.hold.v1``: automation starts nothing more in the contact."""

    actor: str = Field(min_length=1, max_length=ACTOR_MAX_LENGTH)


class ContactResumeNotice(ContactExecutionRef):
    """``passplan.contact.resume.v1``: the contact is handed back to automation."""

    actor: str = Field(min_length=1, max_length=ACTOR_MAX_LENGTH)


class ApprovalRequest(ContactExecutionRef):
    """``passplan.approval.request.v1``: grant or deny ``approval_id`` by ``deadline``.

    For a hazardous template activity the deadline is its earliest start; for a hazardous
    dynamic activity it is the contact's ``contact.start``, and the approval is for that
    contact only (BD-101).
    """

    approval_id: Id
    activity_id: Id
    procedure_id: Id
    deadline: Timestamp


class ContactRequest(Payload):
    """``passplan.contact.request.v1``: a contact is needed between the two times."""

    scid: Id
    reason: str = Field(min_length=1, max_length=REASON_MAX_LENGTH)
    window_start: Timestamp
    window_end: Timestamp


class OperatorActionRecord(Payload):
    """``passplan.operator-action.record.v1``: who did what, why and to what (REQ-063).

    The record's time is the envelope's ``time`` (simulated). ``selection_id`` is set for a
    request on a selection of spacecraft; the IDs and values concerned are set as they
    apply: ``response`` for ``prompt.respond``, ``mode`` for ``dynamic-list-mode.set``.
    """

    scid: Id
    action: OperatorActionKind
    actor: str = Field(min_length=1, max_length=ACTOR_MAX_LENGTH)
    role: str = Field(min_length=1, max_length=ACTOR_MAX_LENGTH)
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)
    selection_id: Id | None = None
    contact_id: ContactId | None = None
    contact_execution_id: Id | None = None
    activity_id: Id | None = None
    task_id: Id | None = None
    prompt_id: Id | None = None
    approval_id: Id | None = None
    response: Literal["retry", "cancel"] | None = None
    mode: Literal["automated", "manual"] | None = None
