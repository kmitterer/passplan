"""The shared clock follower and ``GET /v1/clock`` (design.md §3).

Every application except sim-clock reads the anchor from the compacted
``sim-clock.clock.v1`` topic, from its first offset and without a consumer group, so it
always ends at the latest anchor. The key is always ``clock``, so all anchors are on one
partition, in order: the last one read is the current one.
"""

from __future__ import annotations

import logging
from typing import Any

from contracts import ClockSet, CloudEvent, events, topics
from contracts.fields import Timestamp
from fastapi import APIRouter, Request
from pydantic import BaseModel
from simclock import Anchor, SimClock

from service_kit import actions
from service_kit.kafka import EventConsumer
from service_kit.problem import Problem, ProblemError

log = logging.getLogger(__name__)


def anchor_from_contract(payload: ClockSet) -> Anchor:
    return Anchor(
        sim_epoch=payload.sim_epoch,
        wall_anchor=payload.wall_anchor,
        speed=payload.speed,
        paused=payload.paused,
        clock_version=payload.clock_version,
    )


def contract_from_anchor(anchor: Anchor) -> ClockSet:
    return ClockSet(
        sim_epoch=anchor.sim_epoch,
        wall_anchor=anchor.wall_anchor,
        speed=anchor.speed,
        paused=anchor.paused,
        clock_version=anchor.clock_version,
    )


def clock_follower(clock: SimClock, bootstrap_servers: str, service_name: str) -> EventConsumer:
    """A consumer that applies every ``sim-clock.clock.set`` anchor to ``clock``."""

    async def apply(event: CloudEvent, _record: Any) -> None:
        if event.type != events.CLOCK_SET:
            log.warning(
                "Event ignored: unexpected type on the clock topic",
                extra={
                    "event.action": actions.EVENT_IGNORED,
                    "event.reason": "unexpected-type",
                    "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                },
            )
            return
        payload = event.data_as(ClockSet)
        clock.set_anchor(anchor_from_contract(payload))
        log.info(
            "Clock anchor received",
            extra={
                "event.action": actions.CLOCK_RECEIVED,
                "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                "details": {
                    "speed": payload.speed,
                    "paused": payload.paused,
                    "clock_version": payload.clock_version,
                },
            },
        )

    return EventConsumer(
        "clock-follower",
        bootstrap_servers,
        f"{service_name}-clock",
        [topics.CLOCK.name],
        apply,
        group_id=None,
        auto_offset_reset="earliest",
        replay=True,
    )


class ClockView(BaseModel):
    """This application's view of simulated time."""

    sim_time: Timestamp
    speed: float
    paused: bool
    clock_version: int


def clock_view(clock: SimClock) -> ClockView:
    """The current view; raises 503 problem+json before the first anchor."""
    anchor = clock.anchor
    if anchor is None:
        raise ProblemError(503, "clock-unknown", "No clock anchor received yet")
    return ClockView(
        sim_time=anchor.sim_at(clock.wall.now()),
        speed=anchor.speed,
        paused=anchor.paused,
        clock_version=anchor.clock_version,
    )


router = APIRouter(tags=["clock"])


@router.get(
    "/v1/clock",
    response_model=ClockView,
    responses={503: {"model": Problem, "description": "No clock anchor yet"}},
    summary="This application's simulated time",
)
async def get_clock(request: Request) -> ClockView:
    return clock_view(request.app.state.runtime.clock)
