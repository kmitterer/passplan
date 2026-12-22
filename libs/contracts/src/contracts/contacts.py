"""passplan-executive's contact, task-result and alert events (event-catalog.md §2.3, §2.4).

- ``passplan.contact.reject.v1``: a contact execution was rejected: it overlaps the previous
  contact of its spacecraft (BD-09, ``overlapped_contact_id`` set), or its contact type has
  no template (REQ-004).
- ``passplan.contact.start.v1`` / ``passplan.contact.stop.v1``: AOS - 2 min and LOS + 2 min
  of the predicted times (BD-11).
- ``passplan.contact.complete.v1``: the grade at ``contact.stop``, with every template
  activity's result, including those that never started (BD-71).
- ``passplan.task.complete.v1``: a task finished (pass, fail or cancelled).
- ``passplan.alert.raise.v1``: an alert with a code of design.md §4.5.

All are keyed by SCID.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from contracts.fields import Id
from contracts.payload import Payload
from contracts.tasks import REASON_MAX_LENGTH, ExecutionResult, TaskKind

RejectReason = Literal["overlap", "template-missing"]
ContactResult = Literal["pass", "fail", "skipped"]
ActivityResult = Literal["pass", "fail", "cancelled"]
AlertCode = Literal[
    "contact-rejected",
    "template-missing",
    "activity-invalid",
    "load-at-risk",
    "contact-held-up",
    "approval-missing",
]
AlertSeverity = Literal["info", "warning", "critical"]
MESSAGE_MAX_LENGTH = 500


class ContactExecutionRef(Payload):
    """The fields every contact event carries."""

    scid: Id
    contact_execution_id: Id
    contact_id: Id


class ContactReject(ContactExecutionRef):
    """``passplan.contact.reject.v1``."""

    reason: RejectReason
    overlapped_contact_id: Id | None = None
    """The contact it overlaps; set with reason ``overlap`` and only then."""

    @model_validator(mode="after")
    def _overlap_names_the_contact(self) -> Self:
        if (self.reason == "overlap") != (self.overlapped_contact_id is not None):
            raise ValueError("overlapped_contact_id is set with reason overlap, and only then")
        return self


class ContactStart(ContactExecutionRef):
    """``passplan.contact.start.v1``."""


class ContactStop(ContactExecutionRef):
    """``passplan.contact.stop.v1``."""


class ActivityGrade(Payload):
    """One template activity's result in ``contact.complete``."""

    activity_id: Id
    result: ActivityResult
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)


class ContactComplete(ContactExecutionRef):
    """``passplan.contact.complete.v1`` (REQ-047)."""

    result: ContactResult
    reason: str = Field(max_length=REASON_MAX_LENGTH)
    activities: list[ActivityGrade]


class TaskComplete(Payload):
    """``passplan.task.complete.v1``.

    ``failed_step`` only when a step failed (BD-78); ``executions`` counts the task's
    executions (one per attempt, BD-56).
    """

    scid: Id
    task_id: Id
    activity_id: Id
    kind: TaskKind
    contact_id: Id
    contact_execution_id: Id
    result: ExecutionResult
    failed_step: int | None = Field(default=None, ge=1)
    reason: str = Field(max_length=REASON_MAX_LENGTH)
    executions: int = Field(ge=0)


class AlertRaise(Payload):
    """``passplan.alert.raise.v1`` (design.md §4.5). ``refs`` holds the IDs concerned."""

    scid: Id
    alert_id: Id
    code: AlertCode
    severity: AlertSeverity
    message: str = Field(max_length=MESSAGE_MAX_LENGTH)
    refs: dict[str, Id] = Field(default_factory=dict)
