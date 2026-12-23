"""What became of the activities Mission Planning issued (design.md §6.1, BD-83), and the
contacts passplan-executive asks for (REQ-045).

Reads ``passplan.activity.v1`` (``activity.complete``),
``passplan-administrator.activity.v1`` (``activity.remove``, BD-103) and
``passplan.contact-request.v1``. A ``contact.request``
is logged (action ``contact-request-received``); the demo's Mission Planning plans from its
scenario files and doesn't add contacts. An ``activity.complete`` or ``activity.remove`` for
an ID it issued is logged and recorded in Redis; one for any other ID is ignored. Each partition's
offset is saved in the same Redis transaction, and the consumer starts after it, so no
event is applied twice and none is read again after a restart (REQ-705). Without a saved
offset it starts from the topic's end.
"""

from __future__ import annotations

import logging
from typing import Any

from contracts import ActivityComplete, ActivityRemove, CloudEvent, ContactRequest, events, topics
from contracts.fields import format_time
from pydantic import ValidationError
from service_kit import actions
from service_kit.kafka import EventConsumer

from mission_planning.state import PlanningState

log = logging.getLogger(__name__)

OUTCOMES = {events.ACTIVITY_COMPLETE: "completed", events.ACTIVITY_REMOVE: "removed"}


class OutcomeHandler:
    """Records outcomes of issued activities."""

    def __init__(self, state: PlanningState) -> None:
        self._state = state

    async def __call__(self, event: CloudEvent, record: Any) -> None:
        if event.type == events.CONTACT_REQUEST:
            _contact_request(event)
            await self._state.record_offset(record.topic, record.partition, record.offset)
            return
        outcome = await self._outcome(event)
        await self._state.record_offset(
            record.topic, record.partition, record.offset, outcome=outcome
        )
        if outcome is not None:
            scid, activity_id, details = outcome
            log.info(
                "Activity outcome recorded",
                extra={
                    "event.action": actions.ACTIVITY_OUTCOME_RECORDED,
                    "labels": {
                        "scid": scid,
                        "activity_id": activity_id,
                        "cloudevent_id": event.id,
                        "cloudevent_type": event.type,
                    },
                    "details": {"outcome": details["outcome"]},
                },
            )

    async def _outcome(self, event: CloudEvent) -> tuple[str, str, dict[str, Any]] | None:
        kind = OUTCOMES.get(event.type)
        if kind is None:
            return None
        try:
            payload: ActivityComplete | ActivityRemove = (
                event.data_as(ActivityComplete)
                if event.type == events.ACTIVITY_COMPLETE
                else event.data_as(ActivityRemove)
            )
        except ValidationError:
            log.warning(
                "Event rejected",
                extra={
                    "event.action": actions.EVENT_REJECTED,
                    "event.reason": "invalid-payload",
                    "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                },
            )
            return None
        if not await self._state.issued(payload.scid, payload.activity_id):
            return None  # not one of ours (BD-83)
        details: dict[str, Any] = {
            "outcome": kind,
            "time": format_time(event.time),
            "procedure_id": payload.procedure_id,
        }
        if isinstance(payload, ActivityComplete):
            details |= {"contact_id": payload.contact_id, "task_id": payload.task_id}
        else:
            details["actor"] = payload.actor
        return payload.scid, payload.activity_id, details


def _contact_request(event: CloudEvent) -> None:
    try:
        request = event.data_as(ContactRequest)
    except ValidationError:
        log.warning(
            "Event rejected",
            extra={
                "event.action": actions.EVENT_REJECTED,
                "event.reason": "invalid-payload",
                "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
            },
        )
        return
    log.warning(
        "Contact request received",
        extra={
            "event.action": actions.CONTACT_REQUEST_RECEIVED,
            "event.reason": "not-planned",
            "labels": {"scid": request.scid, "cloudevent_id": event.id},
            "details": {
                "reason": request.reason,
                "window_start": format_time(request.window_start),
                "window_end": format_time(request.window_end),
            },
        },
    )


def outcome_consumer(bootstrap_servers: str, client_id: str, state: PlanningState) -> EventConsumer:
    return EventConsumer(
        "outcome-consumer",
        bootstrap_servers,
        client_id,
        [
            topics.PASSPLAN_ACTIVITY.name,
            topics.ADMINISTRATOR_ACTIVITY.name,
            topics.CONTACT_REQUEST.name,
        ],
        OutcomeHandler(state),
        auto_offset_reset="latest",
        start_offsets=state.next_offsets,
    )
