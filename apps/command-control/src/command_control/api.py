"""command-control HTTP API (design.md §6.3, API; faults §6.7)."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal

from contracts.catalog import Arguments
from contracts.fields import ID_PATTERN
from fastapi import APIRouter, Path, Request
from pydantic import BaseModel
from service_kit import actions
from service_kit.problem import Problem, ProblemError

from command_control.faults import ClearFaults, FaultAccepted, FaultRequest
from command_control.runner import Runner
from command_control.store import public

log = logging.getLogger(__name__)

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


@router.post(
    "/faults",
    status_code=202,
    response_model=FaultAccepted,
    responses={422: {"model": Problem, "description": "Unknown kind, or a field missing or bad"}},
    summary="Inject a fault into the next executions of a procedure, or clear the faults",
    tags=["faults"],
)
async def inject_fault(request: Request, body: FaultRequest) -> FaultAccepted:
    runner: Runner = request.app.state.runner
    fault = body.fault()
    if isinstance(fault, ClearFaults):
        fault_id = str(uuid.uuid4())
        dropped, released = runner.clear_faults()
        log.info(
            "Faults cleared",
            extra={
                "event.action": actions.FAULTS_CLEARED,
                "details": {
                    "fault_id": fault_id,
                    "dropped": dropped,
                    "cancels_released": released,
                },
            },
        )
        return FaultAccepted(fault_id=fault_id, kind=fault.kind)
    fault_id = runner.inject(fault)
    log.info(
        "Fault injected",
        extra={
            "event.action": actions.FAULT_INJECTED,
            "event.outcome": "success",
            "labels": {"scid": fault.scid, "procedure_id": fault.procedure_id},
            "details": {"kind": fault.kind, "fault_id": fault_id, "count": fault.count},
        },
    )
    return FaultAccepted(fault_id=fault_id, kind=fault.kind)
