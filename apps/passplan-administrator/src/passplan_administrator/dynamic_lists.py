"""Dynamic lists in PostgreSQL, with their events in the outbox (design.md §5.3).

Every change is one transaction: lock the spacecraft's ``dynamic_list`` row, apply the
change to the list as it is, record the edit, bump ``list_version`` and stage
``dynamic-list.update`` (and ``activity.remove``) in the outbox. Two changes to one
spacecraft's list never interleave; changes to different spacecraft run in parallel.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from contracts import (
    ActivityAdd,
    ActivityComplete,
    ActivityRemove,
    Arguments,
    CloudEvent,
    DynamicListUpdate,
    ListChange,
    ListedActivity,
    events,
)
from contracts.lists import ChangeKind, Source
from service_kit import actions, tracing
from service_kit.outbox import OutboxRelay, first_delivery, stage_event
from service_kit.postgres import Database
from simclock import SimClock
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from passplan_administrator import lists
from passplan_administrator.metrics import LIST_EDITS

log = logging.getLogger(__name__)

SERVICE = "passplan-administrator"
MISSION_PLANNING = "mission-planning"
EXECUTIVE = "passplan-executive"


IDEMPOTENCY_KEEP = timedelta(hours=24)
"""Idempotency keys are kept 24 h of simulated time (design.md §5.5)."""


@dataclass(frozen=True, slots=True)
class Answer:
    """The HTTP answer to an operator edit: status and JSON body (``None``: no body)."""

    status: int
    body: Any


@dataclass(frozen=True, slots=True)
class Idempotency:
    """An ``Idempotency-Key`` and the fingerprint of the request that carried it."""

    key: str
    fingerprint: str


class ReplayedError(Exception):
    """The key was seen with this request: answer as the first time, change nothing."""

    def __init__(self, answer: Answer) -> None:
        super().__init__("replayed")
        self.answer = answer


class KeyReusedError(Exception):
    """The key was seen with another request (422)."""


@dataclass(frozen=True, slots=True)
class _Row:
    activity_id: str
    procedure_id: str
    arguments: dict[str, Any]
    source: str
    added_at: datetime
    state: str


@dataclass(frozen=True, slots=True)
class _Edit:
    kind: ChangeKind
    activity_id: str
    actor: str
    reason: str | None


class DynamicLists:
    """Reads and changes the dynamic lists."""

    def __init__(self, database: Database, clock: SimClock, relay: OutboxRelay) -> None:
        self._database = database
        self._clock = clock
        self._relay = relay

    # ------------------------------------------------------------------ reads

    async def current(self, scid: str) -> DynamicListUpdate:
        """The list as the latest ``dynamic-list.update`` carried it (version 0 if none)."""
        async with self._database.engine.connect() as connection:
            version = (
                await connection.execute(
                    text("SELECT list_version FROM dynamic_list WHERE scid = :scid"),
                    {"scid": scid},
                )
            ).scalar_one_or_none()
            if not version:
                return DynamicListUpdate(scid=scid, list_version=0, activities=[])
            listed = await _listed(connection, scid)
            edit = (
                await connection.execute(
                    text(
                        "SELECT kind, activity_id, actor, reason FROM list_edit "
                        "WHERE scid = :scid AND list_version = :version"
                    ),
                    {"scid": scid, "version": version},
                )
            ).first()
        last = None if edit is None else _Edit(edit.kind, edit.activity_id, edit.actor, edit.reason)
        return _body(scid, version, listed, last)

    # ------------------------------------------------------------------ operator edits

    async def add_by_operator(
        self,
        scid: str,
        *,
        procedure_id: str,
        arguments: Arguments,
        position: int | None,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        """Add a new activity; its ID is a UUID. Answers 201 ``{activity_id, list}``."""
        activity_id = str(uuid.uuid4())
        now = self._clock.now()

        async def change(connection: AsyncConnection, order: list[str]) -> _Edit | None:
            await _insert_activity(
                connection,
                scid=scid,
                activity_id=activity_id,
                procedure_id=procedure_id,
                arguments=arguments,
                source="operator",
                added_at=now,
                added_by=actor,
            )
            order[:] = lists.insert(order, activity_id, position)
            return _Edit("add", activity_id, actor, reason)

        def answer(body: DynamicListUpdate) -> Answer:
            return Answer(201, {"activity_id": activity_id, "list": body.to_wire()})

        result = await self._operator_change(scid, now, change, answer, idempotency)
        LIST_EDITS.labels("add", "operator").inc()
        return result

    async def move(
        self,
        scid: str,
        activity_id: str,
        *,
        position: int,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        """Move a listed activity; :class:`lists.NotListedError` if it isn't listed."""
        now = self._clock.now()

        async def change(_: AsyncConnection, order: list[str]) -> _Edit | None:
            order[:] = lists.move(order, activity_id, position)
            return _Edit("move", activity_id, actor, reason)

        def answer(body: DynamicListUpdate) -> Answer:
            return Answer(200, body.to_wire())

        result = await self._operator_change(scid, now, change, answer, idempotency)
        LIST_EDITS.labels("move", "operator").inc()
        return result

    async def remove(
        self,
        scid: str,
        activity_id: str,
        *,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        """Remove a listed activity and announce it with ``activity.remove``. Answers 204."""
        now = self._clock.now()

        async def change(connection: AsyncConnection, order: list[str]) -> _Edit | None:
            order[:] = lists.drop(order, activity_id)
            procedure_id = await _close(
                connection, activity_id, "removed", now=now, actor=actor, reason=reason
            )
            removed = ActivityRemove(
                scid=scid,
                activity_id=activity_id,
                procedure_id=procedure_id,
                actor=actor,
                reason=reason,
            )
            await _stage(connection, events.ACTIVITY_REMOVE, scid, now, removed)
            return _Edit("remove", activity_id, actor, reason)

        def answer(_: DynamicListUpdate) -> Answer:
            return Answer(204, None)

        result = await self._operator_change(scid, now, change, answer, idempotency)
        LIST_EDITS.labels("remove", "operator").inc()
        return result

    # ------------------------------------------------------------------ consumed events

    async def add_from_mission_planning(self, event: CloudEvent, topic: str) -> bool:
        """``mission-planning.activity.add``: at the end, once per activity ID (BD-53)."""
        added = event.data_as(ActivityAdd)
        now = self._clock.now()
        applied = False

        async def change(connection: AsyncConnection, order: list[str]) -> _Edit | None:
            nonlocal applied
            if not await first_delivery(connection, event, topic):
                return None
            state = await _state_of(connection, added.activity_id)
            if not lists.accepts_addition(state):
                return None
            await _insert_activity(
                connection,
                scid=added.scid,
                activity_id=added.activity_id,
                procedure_id=added.procedure_id,
                arguments=added.arguments,
                source="mission-planning",
                added_at=event.time,
                added_by=MISSION_PLANNING,
            )
            order[:] = lists.insert(order, added.activity_id)
            applied = True
            return _Edit("add", added.activity_id, MISSION_PLANNING, None)

        await self._change(added.scid, now, change)
        if applied:
            LIST_EDITS.labels("add", MISSION_PLANNING).inc()
        return applied

    async def complete(self, event: CloudEvent, topic: str) -> bool:
        """``passplan.activity.complete``: drop the activity, state ``completed`` (REQ-104)."""
        completed = event.data_as(ActivityComplete)
        now = self._clock.now()
        applied = False

        async def change(connection: AsyncConnection, order: list[str]) -> _Edit | None:
            nonlocal applied
            if not await first_delivery(connection, event, topic):
                return None
            state = await _state_of(connection, completed.activity_id, scid=completed.scid)
            if state == "removed":
                # Only the record changes: the list no longer holds it (design.md §5.3).
                await _close(
                    connection,
                    completed.activity_id,
                    "completed",
                    now=now,
                    actor=EXECUTIVE,
                    reason=None,
                )
                return None
            if state != "listed":
                return None
            order[:] = lists.drop(order, completed.activity_id)
            await _close(
                connection,
                completed.activity_id,
                "completed",
                now=now,
                actor=EXECUTIVE,
                reason=None,
            )
            applied = True
            return _Edit("complete", completed.activity_id, EXECUTIVE, None)

        await self._change(completed.scid, now, change)
        if applied:
            LIST_EDITS.labels("complete", EXECUTIVE).inc()
        return applied

    # ------------------------------------------------------------------ the transaction

    async def _operator_change(
        self,
        scid: str,
        now: datetime,
        apply: Callable[[AsyncConnection, list[str]], Any],
        answer: Callable[[DynamicListUpdate], Answer],
        idempotency: Idempotency | None,
    ) -> Answer:
        result: Answer | None = None

        async def before(connection: AsyncConnection) -> None:
            if idempotency is not None:
                await _replay_if_known(connection, idempotency, now)

        async def after(connection: AsyncConnection, body: DynamicListUpdate) -> None:
            nonlocal result
            result = answer(body)
            if idempotency is not None:
                await _remember(connection, idempotency, now, result)

        await self._change(scid, now, apply, before=before, after=after)
        assert result is not None
        return result

    async def _change(
        self,
        scid: str,
        now: datetime,
        apply: Callable[[AsyncConnection, list[str]], Any],
        *,
        before: Callable[[AsyncConnection], Awaitable[None]] | None = None,
        after: Callable[[AsyncConnection, DynamicListUpdate], Awaitable[None]] | None = None,
    ) -> DynamicListUpdate | None:
        """Lock the list, let ``apply`` change ``order`` and say what it did, then save."""
        async with self._database.engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO dynamic_list (scid, list_version) VALUES (:scid, 0) "
                    "ON CONFLICT (scid) DO NOTHING"
                ),
                {"scid": scid},
            )
            version = (
                await connection.execute(
                    text("SELECT list_version FROM dynamic_list WHERE scid = :scid FOR UPDATE"),
                    {"scid": scid},
                )
            ).scalar_one()
            if before is not None:
                await before(connection)
            listed_before = [row.activity_id for row in await _listed(connection, scid)]
            order = list(listed_before)
            edit: _Edit | None = await apply(connection, order)
            if edit is None:
                return None
            version += 1
            await _save_order(connection, scid, listed_before, order)
            await connection.execute(
                text("UPDATE dynamic_list SET list_version = :version WHERE scid = :scid"),
                {"scid": scid, "version": version},
            )
            await connection.execute(
                text(
                    "INSERT INTO list_edit "
                    "(scid, kind, activity_id, actor, sim_time, reason, list_version) "
                    "VALUES (:scid, :kind, :activity_id, :actor, :sim_time, :reason, :version)"
                ),
                {
                    "scid": scid,
                    "kind": edit.kind,
                    "activity_id": edit.activity_id,
                    "actor": edit.actor,
                    "sim_time": now,
                    "reason": edit.reason,
                    "version": version,
                },
            )
            body = _body(scid, version, await _listed(connection, scid), edit)
            await _stage(connection, events.DYNAMIC_LIST_UPDATE, scid, now, body)
            if after is not None:
                await after(connection, body)
        self._relay.wake()
        log.info(
            "Dynamic list changed",
            extra={
                "event.action": _ACTIONS[edit.kind],
                "event.outcome": "success",
                "user.name": edit.actor,
                "labels": {"scid": scid, "activity_id": edit.activity_id},
                "details": {"list_version": version},
            },
        )
        return body


_ACTIONS: dict[str, str] = {
    "add": actions.ACTIVITY_ADDED,
    "move": actions.ACTIVITY_MOVED,
    "remove": actions.ACTIVITY_REMOVED,
    "complete": actions.ACTIVITY_COMPLETED,
}


def _body(scid: str, version: int, listed: Sequence[_Row], edit: _Edit | None) -> DynamicListUpdate:
    return DynamicListUpdate(
        scid=scid,
        list_version=version,
        activities=[
            ListedActivity(
                activity_id=row.activity_id,
                procedure_id=row.procedure_id,
                arguments=row.arguments,
                added_at=row.added_at,
                source=_source(row.source),
            )
            for row in listed
        ],
        change=None if edit is None else ListChange(kind=edit.kind, activity_id=edit.activity_id),
        changed_by=None if edit is None else edit.actor,
        reason=None if edit is None else edit.reason,
    )


def _source(value: str) -> Source:
    return "operator" if value == "operator" else "mission-planning"


async def _listed(connection: AsyncConnection, scid: str) -> list[_Row]:
    result = await connection.execute(
        text(
            "SELECT activity_id, procedure_id, arguments, source, added_at, state "
            "FROM dynamic_activity WHERE scid = :scid AND state = 'listed' ORDER BY position"
        ),
        {"scid": scid},
    )
    return [
        _Row(
            row.activity_id,
            row.procedure_id,
            row.arguments if isinstance(row.arguments, dict) else json.loads(row.arguments),
            row.source,
            row.added_at,
            row.state,
        )
        for row in result
    ]


async def _state_of(
    connection: AsyncConnection, activity_id: str, *, scid: str | None = None
) -> lists.ActivityState | None:
    query = "SELECT state FROM dynamic_activity WHERE activity_id = :id"
    params: dict[str, Any] = {"id": activity_id}
    if scid is not None:
        query += " AND scid = :scid"
        params["scid"] = scid
    state = (await connection.execute(text(query), params)).scalar_one_or_none()
    if state in ("listed", "completed", "removed"):
        return state  # type: ignore[no-any-return]
    return None


async def _insert_activity(
    connection: AsyncConnection,
    *,
    scid: str,
    activity_id: str,
    procedure_id: str,
    arguments: Arguments,
    source: Source,
    added_at: datetime,
    added_by: str,
) -> None:
    # The position is set by _save_order; a placeholder satisfies ck_position meanwhile.
    await connection.execute(
        text(
            "INSERT INTO dynamic_activity (activity_id, scid, procedure_id, arguments, source, "
            "added_at, added_by, position, state) VALUES (:activity_id, :scid, :procedure_id, "
            "CAST(:arguments AS jsonb), :source, :added_at, :added_by, -1, 'listed')"
        ),
        {
            "activity_id": activity_id,
            "scid": scid,
            "procedure_id": procedure_id,
            "arguments": json.dumps(arguments),
            "source": source,
            "added_at": added_at,
            "added_by": added_by,
        },
    )


async def _close(
    connection: AsyncConnection,
    activity_id: str,
    state: lists.ActivityState,
    *,
    now: datetime,
    actor: str,
    reason: str | None,
) -> str:
    """Mark an activity removed or completed; its procedure ID."""
    procedure_id = (
        await connection.execute(
            text(
                "UPDATE dynamic_activity SET state = :state, position = NULL, closed_at = :now, "
                "closed_by = :actor, reason = :reason WHERE activity_id = :id "
                "RETURNING procedure_id"
            ),
            {"state": state, "now": now, "actor": actor, "reason": reason, "id": activity_id},
        )
    ).scalar_one()
    return str(procedure_id)


async def _replay_if_known(
    connection: AsyncConnection, idempotency: Idempotency, now: datetime
) -> None:
    row = (
        await connection.execute(
            text(
                "SELECT fingerprint, status, body FROM idempotency_key "
                "WHERE key = :key AND created_at > :cutoff"
            ),
            {"key": idempotency.key, "cutoff": now - IDEMPOTENCY_KEEP},
        )
    ).first()
    if row is None:
        return
    if row.fingerprint != idempotency.fingerprint:
        raise KeyReusedError(idempotency.key)
    body = json.loads(row.body) if isinstance(row.body, str) else row.body
    raise ReplayedError(Answer(row.status, body))


async def _remember(
    connection: AsyncConnection, idempotency: Idempotency, now: datetime, answer: Answer
) -> None:
    cutoff = now - IDEMPOTENCY_KEEP
    await connection.execute(
        text("DELETE FROM idempotency_key WHERE created_at <= :cutoff"), {"cutoff": cutoff}
    )
    await connection.execute(
        text(
            "INSERT INTO idempotency_key (key, fingerprint, status, body, created_at) "
            "VALUES (:key, :fingerprint, :status, CAST(:body AS jsonb), :now) "
            "ON CONFLICT (key) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, "
            "status = EXCLUDED.status, body = EXCLUDED.body, created_at = EXCLUDED.created_at"
        ),
        {
            "key": idempotency.key,
            "fingerprint": idempotency.fingerprint,
            "status": answer.status,
            "body": json.dumps(answer.body),
            "now": now,
        },
    )


async def _save_order(
    connection: AsyncConnection, scid: str, before: Sequence[str], after: Sequence[str]
) -> None:
    """Rewrite the positions that changed."""
    old = {activity_id: index for index, activity_id in enumerate(before)}
    for index, activity_id in enumerate(after):
        if old.get(activity_id) != index:
            await connection.execute(
                text(
                    "UPDATE dynamic_activity SET position = :position "
                    "WHERE activity_id = :id AND scid = :scid AND state = 'listed'"
                ),
                {"position": index, "id": activity_id, "scid": scid},
            )


async def _stage(
    connection: AsyncConnection,
    event_type: str,
    scid: str,
    now: datetime,
    payload: DynamicListUpdate | ActivityRemove,
) -> None:
    event = CloudEvent.build(
        type=event_type,
        source=SERVICE,
        time=now,
        subject=scid,
        data=payload,
        traceparent=tracing.current_traceparent(),
    )
    await stage_event(connection, events.EVENT_TOPICS[event_type], scid, event)
