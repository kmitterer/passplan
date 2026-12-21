"""Transactional outbox and inbox (ADR 0006, design.md §2.2, REQ-061).

- :func:`stage` writes an event (or a tombstone) to the ``outbox`` table in the caller's
  transaction, so the state change and its event commit together or not at all.
- :class:`OutboxRelay` publishes unsent rows in order and marks them sent. It wakes when
  :meth:`OutboxRelay.wake` is called after a commit, and polls in case it wasn't.
- :func:`first_delivery` records a consumed event's ID in ``inbox`` in the caller's
  transaction and says whether it is new, so a repeated event changes nothing.

Import this module only in applications installed with ``service-kit[postgres]``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any, Protocol

from contracts import CloudEvent
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from service_kit import actions
from service_kit.backoff import backoff_delays
from service_kit.postgres import Database

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 1.0
BATCH_SIZE = 100
RETENTION_HOURS = 24
"""Sent rows are deleted after this long (real time)."""
INBOX_RETENTION_DAYS = 8
"""Longer than the 7-day retention of the topics read with an inbox."""
PRUNE_EVERY_S = 600.0


class Publisher(Protocol):
    """What the relay publishes with: :class:`service_kit.kafka.EventProducer`."""

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...

    async def publish_tombstone(self, topic: str, key: str) -> None: ...


async def stage(
    connection: AsyncConnection, topic: str, key: str, event: CloudEvent | None, *, event_id: str
) -> None:
    """Add an event to the outbox. ``event`` ``None`` is a tombstone for ``key``."""
    await connection.execute(
        text(
            "INSERT INTO outbox (event_id, event_type, topic, message_key, payload) "
            "VALUES (:event_id, :event_type, :topic, :key, CAST(:payload AS jsonb))"
        ),
        {
            "event_id": event_id,
            "event_type": event.type if event is not None else "tombstone",
            "topic": topic,
            "key": key,
            "payload": json.dumps(event.to_wire()) if event is not None else None,
        },
    )


async def stage_event(connection: AsyncConnection, topic: str, key: str, event: CloudEvent) -> None:
    """Add an event to the outbox, under its own CloudEvents ``id``."""
    await stage(connection, topic, key, event, event_id=event.id)


async def first_delivery(connection: AsyncConnection, event: CloudEvent, topic: str) -> bool:
    """Record ``event`` in ``inbox``; False if it was handled before (TC-48)."""
    result = await connection.execute(
        text(
            "INSERT INTO inbox (event_id, event_type, topic) VALUES (:id, :type, :topic) "
            "ON CONFLICT (event_id) DO NOTHING RETURNING event_id"
        ),
        {"id": event.id, "type": event.type, "topic": topic},
    )
    return result.first() is not None


class OutboxRelay:
    """Publishes the outbox in order. A component: ready once it has caught up once."""

    name = "outbox-relay"

    def __init__(self, database: Database, publisher: Publisher) -> None:
        self._database = database
        self._publisher = publisher
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._caught_up = False
        self._pruned_at: float | None = None

    def wake(self) -> None:
        """Publish now: call after committing a transaction that staged events."""
        self._wake.set()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="outbox-relay")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def check(self) -> bool:
        return self._caught_up

    async def _run(self) -> None:
        await self._database.migrated.wait()
        delays = backoff_delays()
        failing = False
        while True:
            try:
                while await self.publish_pending():
                    pass
                self._caught_up = True
                await self._prune_now_and_then()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not failing:
                    log.warning(
                        "Outbox not published, retrying",
                        extra={
                            "event.action": actions.OUTBOX_PUBLISHED,
                            "event.outcome": "failure",
                            "details": {"error": type(exc).__name__},
                        },
                    )
                failing = True
                await asyncio.sleep(next(delays))
                continue
            if failing:
                log.info(
                    "Outbox published again",
                    extra={"event.action": actions.OUTBOX_PUBLISHED, "event.outcome": "success"},
                )
                failing = False
                delays = backoff_delays()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(POLL_INTERVAL_S):
                    await self._wake.wait()
            self._wake.clear()

    async def publish_pending(self) -> int:
        """Publish one batch of unsent rows in order; the number published."""
        async with self._database.engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT seq, topic, message_key, payload FROM outbox "
                        "WHERE published_at IS NULL ORDER BY seq LIMIT :limit"
                    ),
                    {"limit": BATCH_SIZE},
                )
            ).all()
        for row in rows:
            await self._send(row.topic, row.message_key, row.payload)
            async with self._database.engine.begin() as connection:
                await connection.execute(
                    text("UPDATE outbox SET published_at = now() WHERE seq = :seq"),
                    {"seq": row.seq},
                )
        return len(rows)

    async def _send(self, topic: str, key: str, payload: Any) -> None:
        if payload is None:
            await self._publisher.publish_tombstone(topic, key)
            return
        data = json.loads(payload) if isinstance(payload, str) else payload
        await self._publisher.publish(topic, key, CloudEvent.from_wire(data))

    async def _prune_now_and_then(self) -> None:
        now = time.monotonic()
        if self._pruned_at is not None and now - self._pruned_at < PRUNE_EVERY_S:
            return
        self._pruned_at = now
        async with self._database.engine.begin() as connection:
            await connection.execute(
                text(
                    "DELETE FROM outbox WHERE published_at IS NOT NULL "
                    "AND published_at < now() - make_interval(hours => :hours)"
                ),
                {"hours": RETENTION_HOURS},
            )
            await connection.execute(
                text("DELETE FROM inbox WHERE handled_at < now() - make_interval(days => :days)"),
                {"days": INBOX_RETENTION_DAYS},
            )
