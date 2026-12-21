"""spacecraft HTTP API (design.md §2.3, §6.4)."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from contracts import TelemetryValue
from contracts.fields import ID_PATTERN, Id
from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field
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


class Fault(RequestBody):
    """A fault to inject now. Only ``set-telemetry`` until increment 7."""

    kind: Annotated[str, Field(min_length=1, max_length=64)]
    scid: Id
    values: TelemetryOverrides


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
    response_model=VehicleView,
    responses={
        404: {"model": Problem},
        422: {"model": Problem, "description": "Not valid, or a kind other than set-telemetry"},
        **NOT_READY,
    },
    summary="Inject a fault: set-telemetry sets telemetry values now",
    tags=["faults"],
)
async def inject_fault(request: Request, fault: Fault) -> VehicleView:
    if fault.kind != "set-telemetry":
        raise ProblemError(422, "fault-kind-unsupported", "Only set-telemetry faults are supported")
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
