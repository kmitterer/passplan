"""mission-planning HTTP API: faults on demand (design.md §6.7).

mission-planning has no faults of its own yet; ``POST /v1/faults`` accepts only
``{"kind": "clear"}``, so a scenario or an operator can clear every emulator alike.
"""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from service_kit import actions
from service_kit.bodies import RequestBody
from service_kit.problem import Problem

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1")


class Fault(RequestBody):
    """``POST /v1/faults``: only ``clear``, with no other field."""

    kind: Literal["clear"]


class FaultAccepted(BaseModel):
    """The faults cleared."""

    fault_id: str
    """A UUID."""
    kind: str


@router.post(
    "/faults",
    status_code=202,
    response_model=FaultAccepted,
    responses={422: {"model": Problem, "description": "A kind other than clear, or a field"}},
    summary="Clear the faults (mission-planning has none of its own yet)",
    tags=["faults"],
)
async def inject_fault(fault: Fault) -> FaultAccepted:
    fault_id = str(uuid.uuid4())
    log.info(
        "Faults cleared",
        extra={
            "event.action": actions.FAULTS_CLEARED,
            "details": {"fault_id": fault_id, "dropped": 0},
        },
    )
    return FaultAccepted(fault_id=fault_id, kind=fault.kind)
