"""ground HTTP API (design.md §2.3, §6.5)."""

from __future__ import annotations

from typing import Any

from contracts.fields import Timestamp
from fastapi import APIRouter, Request
from pydantic import BaseModel
from service_kit.problem import Problem, ProblemError

from ground.station import Station

router = APIRouter(prefix="/v1")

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


@router.get(
    "/links",
    response_model=LinkList,
    responses=NOT_READY,
    summary="The links up now",
    tags=["links"],
)
async def list_links(request: Request) -> LinkList:
    station: Station = request.app.state.station
    clock = request.app.state.runtime.clock
    if not clock.known:
        raise ProblemError(503, "clock-unknown", "No clock anchor received yet")
    if not station.loaded.is_set():
        raise ProblemError(503, "state-not-ready", "The schedules are not loaded yet")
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
