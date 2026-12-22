"""command-control HTTP API (design.md §6.3, API)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from contracts.catalog import Arguments
from contracts.fields import ID_PATTERN
from fastapi import APIRouter, Path, Request
from pydantic import BaseModel
from service_kit.problem import Problem, ProblemError

from command_control.runner import Runner
from command_control.store import public

router = APIRouter(prefix="/v1")

ExecutionIdPath = Annotated[str, Path(pattern=ID_PATTERN, description="Execution ID")]


class PromptView(BaseModel):
    prompt_id: str
    text: str


class LogEntry(BaseModel):
    time: str
    """Simulated time of the ``ctx.log`` call."""
    text: str


class ExecutionView(BaseModel):
    """One task execution; fields without a value are left out."""

    execution_id: str
    task_id: str
    scid: str
    procedure_id: str | None = None
    arguments: Arguments | None = None
    state: Literal["requested", "running", "prompting", "complete"]
    step: int | None = None
    """The last verified step."""
    step_count: int | None = None
    result: Literal["pass", "fail", "cancelled"] | None = None
    failed_step: int | None = None
    message: str | None = None
    prompt: PromptView | None = None
    log: list[LogEntry] | None = None
    requested_at: str
    finished_at: str | None = None


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionView,
    response_model_exclude_none=True,
    responses={404: {"model": Problem, "description": "Unknown execution"}},
    summary="One task execution",
)
async def get_execution(execution_id: ExecutionIdPath, request: Request) -> dict[str, Any]:
    runner: Runner = request.app.state.runner
    record = await runner.record(execution_id)
    if record is None:
        raise ProblemError(404, "execution-not-found", title="Execution not found")
    return public(record)
