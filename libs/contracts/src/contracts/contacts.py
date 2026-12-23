"""passplan-executive's contact, task-result and alert events (event-catalog.md §2.3, §2.4).

- ``passplan.contact.reject.v1``: a contact execution was rejected: it overlaps the previous
  contact of its spacecraft (BD-09, ``overlapped_contact_id`` set), or its contact type has
  no template (REQ-004).
- ``passplan.contact.start.v1`` / ``passplan.contact.stop.v1``: AOS - 2 min and LOS + 2 min
  of the predicted times (BD-11).
- ``passplan.contact.complete.v1``: the grade at ``contact.stop``, with every template
  activity's result, including those that never started (BD-71).
- ``passplan.task.complete.v1``: a task finished (pass, fail or cancelled).
- ``passplan.task.prompt.v1``: command-control's prompt, after passplan-executive applied its
  rules (BD-56), for the UI (REQ-042).
- ``passplan.task.stall.v1`` / ``passplan.task.recover.v1``: the watchdog (BD-43, REQ-031).
- ``passplan.alert.raise.v1``: an alert with a code of design.md §4.5.

All are keyed by SCID.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload
from contracts.tasks import (
    PROMPT_TEXT_MAX_LENGTH,
    REASON_MAX_LENGTH,
    ExecutionResult,
    TaskExecution,
    TaskKind,
)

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
StallCause = Literal["begin", "advance", "finish"]
"""What a stalled task waits for (BD-89): ``task.begin``, the next step or its result, or
the ``task.finish`` that confirms a cancel."""
MESSAGE_MAX_LENGTH = 500


class ContactExecutionRef(Payload):
    """The fields every contact event carries."""

    scid: Id
    contact_execution_id: Id
    contact_id: ContactId


class ContactReject(ContactExecutionRef):
    """``passplan.contact.reject.v1``."""

    reason: RejectReason
    overlapped_contact_id: ContactId | None = None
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
    executions (one per attempt, BD-56; design.md §4.9).
    """

    scid: Id
    task_id: Id
    activity_id: Id
    kind: TaskKind
    contact_id: ContactId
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


class TaskPromptNotice(TaskExecution):
    """``passplan.task.prompt.v1``: the current execution of a task prompts (BD-87).

    ``failed_step`` is set only when the latest step failed.
    """

    prompt_id: Id
    failed_step: int | None = Field(default=None, ge=1)
    text: str = Field(max_length=PROMPT_TEXT_MAX_LENGTH)


class TaskStall(TaskExecution):
    """``passplan.task.stall.v1``: no ``task.begin``, progress or cancel confirmation for the
    watchdog interval (30 s simulated). ``since`` is when the task began to wait."""

    since: Timestamp
    waiting_for: StallCause


class TaskRecover(TaskExecution):
    """``passplan.task.recover.v1``: a stalled task goes on. ``since`` is the ``since`` of the
    stall it ends."""

    since: Timestamp
