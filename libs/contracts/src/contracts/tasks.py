"""Task events between passplan-executive and command-control (design.md §6.3).

passplan-executive asks with ``passplan.task.execute.v1`` and ``passplan.task.cancel.v1`` on
``passplan.task.v1``; command-control answers on ``command-control.task.v1`` with
``task.begin``, ``task.advance``, ``task.prompt`` and ``task.finish``. Every event is keyed by
SCID; command-control copies the ``traceparent`` of the ``task.execute`` into its answers.
``execution_id`` is the idempotency key of an execution (REQ-030).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from contracts.catalog import Arguments
from contracts.fields import Id
from contracts.payload import Payload

TaskKind = Literal["template", "dynamic"]
"""Whether the task runs a template activity or a dynamic one (BD-79)."""

ExecutionResult = Literal["pass", "fail", "cancelled"]
"""How a task execution ended (BD-34)."""

PROMPT_TEXT_MAX_LENGTH = 500
REASON_MAX_LENGTH = 500
MESSAGE_MAX_LENGTH = 500


class TaskExecution(Payload):
    """The fields every task event carries."""

    scid: Id
    task_id: Id
    execution_id: Id


class TaskExecute(TaskExecution):
    """``passplan.task.execute.v1``: run a procedure for a task (REQ-030)."""

    procedure_id: Id
    arguments: Arguments = Field(default_factory=dict)
    activity_id: Id
    kind: TaskKind
    contact_execution_id: Id


class TaskCancel(TaskExecution):
    """``passplan.task.cancel.v1``: cancel an execution (operator, prompt response or bound)."""

    reason: str = Field(max_length=REASON_MAX_LENGTH)


class TaskBegin(TaskExecution):
    """``command-control.task.begin.v1``: the script loaded; it has ``step_count`` steps."""

    step_count: int = Field(ge=1)


class TaskAdvance(TaskExecution):
    """``command-control.task.advance.v1``: step ``step`` of ``step_count`` was verified."""

    step: int = Field(ge=1)
    step_count: int = Field(ge=1)


class TaskPrompt(TaskExecution):
    """``command-control.task.prompt.v1``: the procedure asks for direction (BD-20).

    ``failed_step`` is set only when the latest step failed (BD-87).
    """

    prompt_id: Id
    failed_step: int | None = Field(default=None, ge=1)
    text: str = Field(max_length=PROMPT_TEXT_MAX_LENGTH)


class TaskFinish(TaskExecution):
    """``command-control.task.finish.v1``: the execution ended.

    ``step`` is the last verified step (0 if none); ``failed_step`` is set only for a failed
    step, and only with result ``fail`` (BD-78).
    """

    result: ExecutionResult
    step: int = Field(ge=0)
    failed_step: int | None = Field(default=None, ge=1)
    message: str = Field(max_length=MESSAGE_MAX_LENGTH)

    @model_validator(mode="after")
    def _failed_step_only_on_fail(self) -> TaskFinish:
        if self.failed_step is not None and self.result != "fail":
            raise ValueError("failed_step is only for result fail")
        return self
