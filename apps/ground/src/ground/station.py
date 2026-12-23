"""The ground station: schedules, signals and the RF gate (design.md §6.5, ADR 0008).

A component: ready once its state is loaded from Redis. It follows the latest contact
schedule per spacecraft, publishes ``signal.acquire`` and ``signal.lose`` on
``ground.contact-status.v1`` as they fall due, and lets telecommands and frames through only
while the spacecraft's link is up.

A signal's record is saved before the signal is published, so a restart never publishes
it twice. The schedules are saved with their partition offset in one transaction. A
telecommand or frame is gated on its envelope ``time`` (when it was sent or sampled), then
forwarded, then its offset saved: a restart may forward it again, never lose it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Protocol

import redis.asyncio as aioredis
from contracts import (
    CloudEvent,
    ContactScheduleUpdate,
    ContactSignal,
    DownlinkFrame,
    Telecommand,
    TelemetryFrame,
    events,
    topics,
)
from contracts.payload import Payload
from pydantic import ValidationError
from service_kit import actions
from service_kit.backoff import retrying
from service_kit.kafka import EventConsumer
from service_kit.redis_keys import Ground
from service_kit.redis_store import next_offsets
from simclock import SimClock

from ground import metrics
from ground.links import LinkFault, LinkFaultKind, Links, Signal, SignalRecord

log = logging.getLogger(__name__)

SERVICE = "ground"
LOST_TTL_S = 3600
"""Keep a lost contact's record an hour (real), as docs/redis-keys.md says."""

SIGNAL_TYPES = {"acquire": events.SIGNAL_ACQUIRE, "lose": events.SIGNAL_LOSE}
SIGNAL_ACTIONS = {"acquire": actions.SIGNAL_ACQUIRED, "lose": actions.SIGNAL_LOST}


class Publisher(Protocol):
    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...


class Station:
    """Schedules, signals and the gate."""

    name = "station"

    def __init__(
        self,
        clock: SimClock,
        publisher: Publisher,
        redis: aioredis.Redis,
        *,
        ready_to_publish: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self._clock = clock
        self._publisher = publisher
        self._redis = redis
        self._ready_to_publish = ready_to_publish
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.links = Links()
        self.loaded = asyncio.Event()

    # ------------------------------------------------------------------ component

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="station")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def check(self) -> bool:
        return self.loaded.is_set()

    async def _run(self) -> None:
        await self._clock.wait_known()
        if self._ready_to_publish is not None:
            await self._ready_to_publish()
        await retrying("redis", self.load)
        await self.run()

    async def load(self) -> None:
        """Read the schedules and the records of contacts acquired or under way."""
        async with self._lock:
            raw: dict[Any, Any] = await self._redis.hgetall(Ground.SCHEDULES)
            now = self._clock.now()
            for text in raw.values():
                self.links.apply(ContactScheduleUpdate.from_wire(json.loads(text)), now)
            acquired: set[Any] = await self._redis.smembers(Ground.CONTACTS_ACQUIRED)
            wanted = acquired | set(self.links.current_contacts(now))
            for contact_id in sorted(wanted):
                record: dict[Any, Any] = await self._redis.hgetall(Ground.contact(contact_id))
                if record:
                    self.links.records[contact_id] = SignalRecord.from_record(record)
        self.loaded.set()

    # ------------------------------------------------------------------ signals

    async def run(self) -> None:
        """Publish the signals as they fall due, for ever."""
        while True:
            await self.tick()
            due = self.links.next_due(self._clock.now())
            self._wake.clear()
            await self._clock.wait_event(self._wake, due)

    async def tick(self) -> None:
        async with self._lock:
            for signal in self.links.signals(self._clock.now()):
                await retrying("redis", partial(self._save_signal, signal.record))
                await self._publish_signal(signal)

    async def _save_signal(self, record: SignalRecord) -> None:
        key = Ground.contact(record.contact_id)
        mapping: dict[Any, Any] = record.to_record()
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=mapping)
            if record.acquired:
                pipe.sadd(Ground.CONTACTS_ACQUIRED, record.contact_id)
            else:
                pipe.srem(Ground.CONTACTS_ACQUIRED, record.contact_id)
                pipe.expire(key, LOST_TTL_S)
            await pipe.execute()

    async def _publish_signal(self, signal: Signal) -> None:
        record = signal.record
        time = record.acquired_at if signal.kind == "acquire" else record.lost_at
        assert time is not None
        payload = ContactSignal(
            scid=record.scid, contact_id=record.contact_id, antenna=record.antenna, time=time
        )
        await self._publish(SIGNAL_TYPES[signal.kind], record.scid, payload, time=time)
        metrics.SIGNALS.labels(signal.kind).inc()
        log.info(
            "Signal published",
            extra={
                "event.action": SIGNAL_ACTIONS[signal.kind],
                "event.outcome": "success",
                "labels": {"scid": record.scid, "contact_id": record.contact_id},
                "details": {"antenna": record.antenna},
            },
        )

    # ------------------------------------------------------------------ faults (§6.7)

    async def inject(
        self, scid: str, contact_id: str, kind: LinkFaultKind, seconds: float = 0.0
    ) -> str:
        """Put a fault on a contact's link now; its ID. The signals follow at once."""
        async with self._lock:
            fault = LinkFault(str(uuid.uuid4()), kind, self._clock.now(), seconds)
            self.links.add_fault(scid, contact_id, fault)
        self._wake.set()
        return fault.fault_id

    async def clear_faults(self) -> int:
        """Remove every fault; how many there were."""
        async with self._lock:
            count = self.links.clear_faults(self._clock.now())
        self._wake.set()
        return count

    # ------------------------------------------------------------------ schedules

    async def handle_schedule(self, event: CloudEvent, record: Any) -> None:
        """A ``mission-planning.contact-schedule.v1`` record: the spacecraft's new snapshot."""
        await self.loaded.wait()
        async with self._lock:
            update = self._read(event, events.CONTACT_SCHEDULE_UPDATE, ContactScheduleUpdate)
            used = update is not None and self.links.apply(update, self._clock.now())
            await retrying("redis", partial(self._save_schedule, update if used else None, record))
        if update is not None and used:
            self._wake.set()
            log.info(
                "Schedule applied",
                extra={
                    "event.action": actions.SCHEDULE_APPLIED,
                    "event.outcome": "success",
                    "labels": {"scid": update.scid, "cloudevent_id": event.id},
                    "details": {
                        "schedule_version": update.schedule_version,
                        "contacts": len(update.contacts),
                    },
                },
            )

    async def _save_schedule(self, update: ContactScheduleUpdate | None, record: Any) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            if update is not None:
                pipe.hset(Ground.SCHEDULES, update.scid, json.dumps(update.to_wire()))
            pipe.set(Ground.offset(record.topic, record.partition), str(record.offset))
            await pipe.execute()

    # ------------------------------------------------------------------ the gate

    async def handle_rf(self, event: CloudEvent, record: Any) -> None:
        """A record of either RF topic, by its topic."""
        if record.topic == topics.UPLINK.name:
            await self.handle_uplink(event, record)
        else:
            await self.handle_downlink(event, record)

    async def handle_uplink(self, event: CloudEvent, record: Any) -> None:
        """``command-control.uplink.v1`` → ``ground.space-uplink.v1`` while the link is up."""
        await self.loaded.wait()
        telecommand = self._read(event, events.TELECOMMAND_SEND, Telecommand)
        if telecommand is not None:
            contact = self.links.link(telecommand.scid, event.time)
            if contact is None:
                self._dropped("uplink", actions.UPLINK_DROPPED, event, telecommand.scid)
            else:
                await self._forward(
                    events.TELECOMMAND_FORWARD, event, telecommand.scid, telecommand
                )
                metrics.RF.labels("uplink", "forwarded").inc()
        await retrying("redis", partial(self._save_offset, record))

    async def handle_downlink(self, event: CloudEvent, record: Any) -> None:
        """``spacecraft.space-downlink.v1`` → ``ground.downlink.v1`` while the link is up."""
        await self.loaded.wait()
        frame = self._read(event, events.TELEMETRY_SEND, TelemetryFrame)
        if frame is not None:
            contact = self.links.link(frame.scid, event.time)
            if contact is None:
                self._dropped("downlink", actions.DOWNLINK_DROPPED, event, frame.scid)
            else:
                forwarded = DownlinkFrame(
                    **frame.model_dump(), contact_id=contact.contact_id, antenna=contact.antenna
                )
                await self._forward(events.TELEMETRY_FORWARD, event, frame.scid, forwarded)
                metrics.RF.labels("downlink", "forwarded").inc()
        await retrying("redis", partial(self._save_offset, record))

    async def _forward(self, event_type: str, event: CloudEvent, scid: str, data: Payload) -> None:
        await self._publish(event_type, scid, data, time=event.time, traceparent=event.traceparent)

    def _dropped(self, direction: str, action: str, event: CloudEvent, scid: str) -> None:
        metrics.RF.labels(direction, "dropped").inc()
        log.info(
            "Dropped outside a contact",
            extra={
                "event.action": action,
                "event.outcome": "failure",
                "event.reason": "no-link",
                "labels": {"scid": scid, "cloudevent_id": event.id},
            },
        )

    async def _save_offset(self, record: Any) -> None:
        await self._redis.set(Ground.offset(record.topic, record.partition), str(record.offset))

    # ------------------------------------------------------------------ helpers

    def _read[P: Payload](self, event: CloudEvent, event_type: str, model: type[P]) -> P | None:
        if event.type != event_type:
            return None
        try:
            return event.data_as(model)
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

    async def _publish(
        self,
        event_type: str,
        scid: str,
        data: Payload,
        *,
        time: Any,
        traceparent: str | None = None,
    ) -> None:
        event = CloudEvent.build(
            type=event_type,
            source=SERVICE,
            time=time,
            subject=scid,
            data=data,
            traceparent=traceparent,
        )
        topic = events.EVENT_TOPICS[event_type]
        await retrying("kafka", partial(self._publisher.publish, topic, scid, event))


def consumers(
    bootstrap_servers: str, client_id: str, station: Station, redis: aioredis.Redis
) -> list[EventConsumer]:
    """The schedule consumer (from the start of the compacted topic) and the RF gate.

    One consumer serves both RF directions: an idle consumer polls the broker every
    ``FETCH_MAX_WAIT_MS``, which costs about 2 % of a core, and ground's CPU quota is
    small (#26).
    """

    async def offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return await next_offsets(redis, Ground.offset, topic, partitions)

    return [
        EventConsumer(
            "schedule-consumer",
            bootstrap_servers,
            client_id,
            [topics.CONTACT_SCHEDULE.name],
            station.handle_schedule,
            auto_offset_reset="earliest",
            start_offsets=offsets,
        ),
        EventConsumer(
            "rf-consumer",
            bootstrap_servers,
            client_id,
            [topics.UPLINK.name, topics.SPACE_DOWNLINK.name],
            station.handle_rf,
            auto_offset_reset="latest",
            start_offsets=offsets,
        ),
    ]
