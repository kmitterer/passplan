"""spacecraft HTTP API (design.md §2.3, §6.4; faults §6.7)."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal, Self

from contracts import TelemetryValue
from contracts.fields import ID_PATTERN, Id
from contracts.rf import CommandName
from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, Field, model_validator
from service_kit import actions
from service_kit.bodies import RequestBody
from service_kit.problem import Problem, ProblemError

from spacecraft.fleet import Fleet, UnknownVehicleError

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1")

ScidPath = Annotated[str, Path(pattern=ID_PATTERN, description="Spacecraft ID")]
NOT_READY: dict[int | str, dict[str, Any]] = {
    503: {"model": Problem, "description": "Clock or vehicles not ready"}
}


class VehicleView(BaseModel):
    """A vehicle's telemetry values now."""

    scid: str
    values: dict[str, TelemetryValue]


class VehicleList(BaseModel):
    """Every vehicle's telemetry values now (design.md §6.6)."""

    spacecraft: list[VehicleView]


class TelemetryOverrides(RequestBody):
    """The values a ``set-telemetry`` fault may set; at least one."""

    battery_soc: Annotated[float, Field(ge=0, le=100)] | None = None
    storage_used_pct: Annotated[float, Field(ge=0, le=100)] | None = None
    temperature_c: Annotated[float, Field(ge=-100, le=200)] | None = None
    safe_mode: bool | None = None
    schedule_version: Annotated[int, Field(ge=0, strict=True)] | None = Field(
        default=None,
        description="The active schedule version the vehicle reports (an uploaded load not "
        "taking effect, BD-107); a later LOAD_SPC sets it again",
    )


FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "set-telemetry": (frozenset({"scid", "values"}), frozenset()),
    "reject-command": (frozenset({"scid", "command", "reason"}), frozenset({"count"})),
    "clear": (frozenset(), frozenset()),
}
"""The fields each kind needs, and those it may also take."""


class Fault(RequestBody):
    """``POST /v1/faults`` (design.md §6.4, §6.7): ``kind`` and the fields of that kind.

    ``set-telemetry``: scid, values (sets them now; answers 200 with the vehicle's values).
    ``reject-command``: scid, command, reason, optional count (default 1): the next
    ``count`` commands of that name for that spacecraft are rejected with ``reason``.
    ``clear``: nothing else; drops the pending ``reject-command`` faults.
    """

    kind: Literal["set-telemetry", "reject-command", "clear"]
    scid: Id | None = None
    values: TelemetryOverrides | None = None
    command: CommandName | None = None
    reason: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    count: Annotated[int, Field(ge=1, le=1000)] | None = None

    @model_validator(mode="after")
    def _fields_of_the_kind(self) -> Self:
        needed, optional = FIELDS[self.kind]
        given = {name for name in self.model_fields_set if getattr(self, name) is not None}
        given.discard("kind")
        if missing := sorted(needed - given):
            raise ValueError(f"{self.kind} needs {', '.join(missing)}")
        if extra := sorted(given - needed - optional):
            raise ValueError(f"{self.kind} takes no {', '.join(extra)}")
        return self


class FaultAccepted(BaseModel):
    """A fault accepted (or the faults cleared)."""

    fault_id: str
    """A UUID."""
    kind: str


def _fleet(request: Request) -> Fleet:
    fleet: Fleet = request.app.state.fleet
    if not request.app.state.runtime.clock.known:
        raise ProblemError(503, "clock-unknown", "No clock anchor received yet")
    if not fleet.loaded.is_set():
        raise ProblemError(503, "vehicles-not-ready", "The vehicles are not loaded yet")
    return fleet


def _unknown() -> ProblemError:
    return ProblemError(404, "spacecraft-not-found", "No such spacecraft")


@router.get(
    "/spacecraft",
    response_model=VehicleList,
    responses=NOT_READY,
    summary="Every vehicle's telemetry values now",
    tags=["spacecraft"],
)
async def list_vehicles(request: Request) -> VehicleList:
    fleet = _fleet(request)
    return VehicleList(
        spacecraft=[
            VehicleView(scid=scid, values=fleet.values_now(scid)) for scid in fleet.vehicles
        ]
    )


@router.get(
    "/spacecraft/{scid}",
    response_model=VehicleView,
    responses={404: {"model": Problem}, **NOT_READY},
    summary="One vehicle's telemetry values now",
    tags=["spacecraft"],
)
async def get_vehicle(request: Request, scid: ScidPath) -> VehicleView:
    fleet = _fleet(request)
    try:
        return VehicleView(scid=scid, values=fleet.values_now(scid))
    except UnknownVehicleError as exc:
        raise _unknown() from exc


@router.post(
    "/faults",
    response_model=None,
    responses={
        200: {"model": VehicleView, "description": "set-telemetry: the vehicle's values now"},
        202: {"model": FaultAccepted, "description": "reject-command or clear: accepted"},
        404: {"model": Problem},
        422: {"model": Problem, "description": "Unknown kind, or a field missing or bad"},
        **NOT_READY,
    },
    summary="Inject a fault: set telemetry values now, reject the next commands, or clear",
    tags=["faults"],
)
async def inject_fault(
    request: Request, response: Response, fault: Fault
) -> VehicleView | FaultAccepted:
    if fault.kind == "set-telemetry":
        return await _set_telemetry(request, fault)
    response.status_code = 202
    if fault.kind == "clear":
        fault_id = str(uuid.uuid4())
        cleared = request.app.state.fleet.clear_faults()
        log.info(
            "Faults cleared",
            extra={
                "event.action": actions.FAULTS_CLEARED,
                "details": {"fault_id": fault_id, "dropped": cleared},
            },
        )
        return FaultAccepted(fault_id=fault_id, kind=fault.kind)
    assert fault.scid is not None
    assert fault.command is not None
    assert fault.reason is not None
    fleet = _fleet(request)
    try:
        fault_id = fleet.reject_command(fault.scid, fault.command, fault.reason, fault.count or 1)
    except UnknownVehicleError as exc:
        raise _unknown() from exc
    log.info(
        "Fault injected",
        extra={
            "event.action": actions.FAULT_INJECTED,
            "event.outcome": "success",
            "labels": {"scid": fault.scid},
            "details": {
                "kind": fault.kind,
                "fault_id": fault_id,
                "command": fault.command,
                "count": fault.count or 1,
            },
        },
    )
    return FaultAccepted(fault_id=fault_id, kind=fault.kind)


async def _set_telemetry(request: Request, fault: Fault) -> VehicleView:
    assert fault.scid is not None
    assert fault.values is not None
    overrides: dict[str, TelemetryValue] = fault.values.model_dump(exclude_none=True)
    if not overrides:
        raise ProblemError(422, "no-values", "Give at least one value to set")
    fleet = _fleet(request)
    try:
        values = await fleet.set_values(fault.scid, overrides)
    except UnknownVehicleError as exc:
        raise _unknown() from exc
    log.info(
        "Fault injected",
        extra={
            "event.action": actions.FAULT_INJECTED,
            "event.outcome": "success",
            "labels": {"scid": fault.scid},
            "details": {"kind": fault.kind, "fields": sorted(overrides)},
        },
    )
    return VehicleView(scid=fault.scid, values=values)
