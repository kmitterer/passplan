"""Events passplan-administrator consumes (design.md §5.3).

- ``mission-planning.activity.add`` on ``mission-planning.activity.v1``;
- ``passplan.activity.complete`` on ``passplan.activity.v1``. Its own
  ``passplan.activity.remove`` on the same topic is skipped.

One consumer group, named after the application. Each event's ID goes in ``inbox`` in the
transaction that applies it, and the offset is committed after it, so a repeated event
changes nothing. A payload that doesn't validate is logged and skipped; a database error
is retried with backoff, so no event is lost while PostgreSQL is away.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from contracts import CloudEvent, events, topics
from pydantic import ValidationError
from service_kit import actions
from service_kit.backoff import backoff_delays
from service_kit.kafka import EventConsumer
from service_kit.postgres import Database
from simclock import SimClock
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from passplan_administrator.dynamic_lists import DynamicLists

log = logging.getLogger(__name__)

GROUP = "passplan-administrator"
TOPICS = (topics.MISSION_PLANNING_ACTIVITY.name, topics.PASSPLAN_ACTIVITY.name)
OWN_EVENTS = frozenset({events.ACTIVITY_REMOVE})


class ActivityHandler:
    """Applies consumed activity events to the dynamic lists."""

    def __init__(self, lists: DynamicLists, database: Database, clock: SimClock) -> None:
        self._lists = lists
        self._database = database
        self._clock = clock

    async def __call__(self, event: CloudEvent, record: Any) -> None:
        topic: str = record.topic
        if event.type in OWN_EVENTS:
            return
        if event.type == events.ACTIVITY_ADD:
            apply = self._lists.add_from_mission_planning
        elif event.type == events.ACTIVITY_COMPLETE:
            apply = self._lists.complete
        else:
            _ignored(event, topic, "unexpected-type")
            return
        model = events.PAYLOAD_MODELS[event.type]
        try:
            payload = event.data_as(model)
        except ValidationError:
            _rejected(event, topic)
            return
        await self._database.migrated.wait()
        await self._clock.wait_known()
        applied = await _retry_transient(lambda: apply(event, topic))
        if not applied:
            labels: dict[str, str] = {"cloudevent_id": event.id, "cloudevent_type": event.type}
            for name in ("scid", "activity_id"):
                value = getattr(payload, name, None)
                if isinstance(value, str):
                    labels[name] = value
            log.info(
                "Event changed nothing: duplicate, or the activity is known or not listed",
                extra={
                    "event.action": actions.EVENT_DUPLICATE,
                    "labels": {"topic": topic, **labels},
                },
            )


def is_transient(exc: BaseException) -> bool:
    """A database error that may go away: the connection, not the statement."""
    if isinstance(exc, (OperationalError, InterfaceError)):
        return True
    if isinstance(exc, DBAPIError):
        return bool(exc.connection_invalidated)
    return isinstance(exc, (OSError, TimeoutError))


async def _retry_transient(operation: Callable[[], Awaitable[bool]]) -> bool:
    delays = backoff_delays()
    attempt = 0
    while True:
        try:
            return await operation()
        except Exception as exc:
            if not is_transient(exc):
                raise
            attempt += 1
            log.log(
                logging.WARNING if attempt == 1 else logging.DEBUG,
                "Dependency not reachable, retrying",
                extra={
                    "event.action": actions.DEPENDENCY_UNAVAILABLE,
                    "event.outcome": "failure",
                    "details": {
                        "dependency": "postgres",
                        "attempt": attempt,
                        "error": type(exc).__name__,
                    },
                },
            )
            await asyncio.sleep(next(delays))


def _rejected(event: CloudEvent, topic: str) -> None:
    """A CloudEvent whose payload doesn't validate (design.md §6.6)."""
    log.warning(
        "Event rejected",
        extra={
            "event.action": actions.EVENT_REJECTED,
            "event.reason": "invalid-payload",
            "labels": {"topic": topic, "cloudevent_id": event.id, "cloudevent_type": event.type},
        },
    )


def _ignored(event: CloudEvent, topic: str, reason: str) -> None:
    log.warning(
        "Event ignored",
        extra={
            "event.action": actions.EVENT_IGNORED,
            "event.reason": reason,
            "labels": {"topic": topic, "cloudevent_id": event.id, "cloudevent_type": event.type},
        },
    )


def activity_consumer(bootstrap_servers: str, handler: ActivityHandler) -> EventConsumer:
    return EventConsumer(
        "activity-consumer",
        bootstrap_servers,
        GROUP,
        TOPICS,
        handler,
        group_id=GROUP,
        auto_offset_reset="earliest",
    )
