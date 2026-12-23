"""ground HTTP API (design.md §2.3, §6.5; faults §6.7)."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal, Self

from contracts.fields import ContactId, Id, Timestamp
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator
from service_kit import actions
from service_kit.bodies import RequestBody
from service_kit.problem import Problem, ProblemError

from ground.station import Station

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1")

MAX_SECONDS = 86400.0
Seconds = Annotated[float, Field(gt=0, le=MAX_SECONDS, allow_inf_nan=False)]
FIELDS: dict[str, frozenset[str]] = {
    "no-link": frozenset({"scid", "contact_id"}),
    "drop-early": frozenset({"scid", "contact_id", "seconds_before_los"}),
    "late-aos": frozenset({"scid", "contact_id", "seconds"}),
    "clear": frozenset(),
}
"""The fields each kind needs; it takes no others."""

NOT_READY: dict[int | str, dict[str, Any]] = {
    503: {"model": Problem, "description": "Clock or state not ready"}
}


class Link(BaseModel):
    """A link up now: the contact whose [AOS, LOS) holds the simulated time."""

    scid: str
    contact_id: str
    antenna: str
    aos: Timestamp
    los: Timestamp


class LinkList(BaseModel):
    """The links up now (design.md §6.6)."""

    links: list[Link]


class Fault(RequestBody):
    """``POST /v1/faults`` (design.md §6.7): ``kind`` and the fields of that kind, no others.

    ``no-link``: scid, contact_id. ``drop-early``: scid, contact_id, seconds_before_los.
    ``late-aos``: scid, contact_id, seconds. ``clear``: nothing else. A fault applies to
    that one contact (no ``count``); a newer fault of the same kind replaces an older one.
    """

    kind: Literal["no-link", "drop-early", "late-aos", "clear"]
    scid: Id | None = None
    contact_id: ContactId | None = None
    seconds_before_los: Seconds | None = None
    seconds: Seconds | None = None

    @model_validator(mode="after")
    def _fields_of_the_kind(self) -> Self:
        needed = FIELDS[self.kind]
        given = {name for name in self.model_fields_set if getattr(self, name) is not None}
        given.discard("kind")
        if missing := sorted(needed - given):
            raise ValueError(f"{self.kind} needs {', '.join(missing)}")
        if extra := sorted(given - needed):
            raise ValueError(f"{self.kind} takes no {', '.join(extra)}")
        return self


class FaultAccepted(BaseModel):
    """A fault accepted (or the faults cleared)."""

    fault_id: str
    """A UUID."""
    kind: str


def _ready(request: Request) -> Station:
    station: Station = request.app.state.station
    if not request.app.state.runtime.clock.known:
        raise ProblemError(503, "clock-unknown", "No clock anchor received yet")
    if not station.loaded.is_set():
        raise ProblemError(503, "state-not-ready", "The schedules are not loaded yet")
    return station


@router.get(
    "/links",
    response_model=LinkList,
    responses=NOT_READY,
    summary="The links up now",
    tags=["links"],
)
async def list_links(request: Request) -> LinkList:
    station = _ready(request)
    clock = request.app.state.runtime.clock
    return LinkList(
        links=[
            Link(
                scid=scid,
                contact_id=contact.contact_id,
                antenna=contact.antenna,
                aos=contact.aos,
                los=contact.los,
            )
            for scid, contact in station.links.links(clock.now())
        ]
    )


@router.post(
    "/faults",
    status_code=202,
    response_model=FaultAccepted,
    responses={
        422: {"model": Problem, "description": "Unknown kind, or a field missing or bad"},
        **NOT_READY,
    },
    summary="Inject a fault into a contact's link, or clear the faults",
    tags=["faults"],
)
async def inject_fault(request: Request, fault: Fault) -> FaultAccepted:
    station = _ready(request)
    if fault.kind == "clear":
        fault_id = str(uuid.uuid4())
        cleared = await station.clear_faults()
        log.info(
            "Faults cleared",
            extra={
                "event.action": actions.FAULTS_CLEARED,
                "details": {"fault_id": fault_id, "dropped": cleared},
            },
        )
        return FaultAccepted(fault_id=fault_id, kind=fault.kind)
    assert fault.scid is not None
    assert fault.contact_id is not None
    seconds = fault.seconds_before_los or fault.seconds or 0.0
    fault_id = await station.inject(fault.scid, fault.contact_id, fault.kind, seconds)
    log.info(
        "Fault injected",
        extra={
            "event.action": actions.FAULT_INJECTED,
            "event.outcome": "success",
            "labels": {"scid": fault.scid, "contact_id": fault.contact_id},
            "details": {"kind": fault.kind, "fault_id": fault_id, "seconds": seconds},
        },
    )
    return FaultAccepted(fault_id=fault_id, kind=fault.kind)
