"""The vehicles of the scenario, on simulated time (design.md §6.4, ADR 0008).

A component: ready once every vehicle is loaded from Redis (or created). One loop sends the
frames and applies the timed effects as they fall due; telecommands from
``ground.space-uplink.v1`` are applied as they arrive. Every change is saved in
``spacecraft:vehicle:{scid}``, a telecommand's together with its partition offset, so after
a restart the vehicle carries on from where it was and no telecommand is applied twice.
Frames that fell due while the emulator was down are not sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import redis.asyncio as aioredis
from contracts import CloudEvent, Telecommand, TelemetryValue, events, topics
from pydantic import ValidationError
from service_kit import actions
from service_kit.backoff import retrying
from service_kit.kafka import EventConsumer
from service_kit.redis_keys import Spacecraft
from service_kit.redis_store import next_offsets
from simclock import SimClock

from spacecraft import metrics
from spacecraft.scenario import load_scids
from spacecraft.vehicle import Frame, Vehicle

log = logging.getLogger(__name__)
REJECTED_BY_FAULT = "command-rejected"
"""``event.reason`` of a telecommand a ``reject-command`` fault rejected (#47)."""

SERVICE = "spacecraft"
STOP_FLUSH_S = 2.0
MAX_COMMITS = 8
"""Ticks whose commit may be outstanding; then a tick waits (Kafka or Redis down or slow)."""


Message = tuple[str, str, CloudEvent]


class Publisher(Protocol):
    async def publish_many(self, messages: Sequence[Message]) -> None: ...

    async def queue_many(self, messages: Sequence[Message]) -> asyncio.Future[None]: ...


class UnknownVehicleError(LookupError):
    """No vehicle with this SCID."""


@dataclass
class Rejection:
    """A ``reject-command`` fault (design.md §6.7): the next ``remaining`` commands of that
    name for that spacecraft are rejected with ``reason``."""

    fault_id: str
    scid: str
    command: str
    reason: str
    remaining: int


class Fleet:
    """Every vehicle of the scenario."""

    name = "fleet"

    def __init__(
        self,
        clock: SimClock,
        publisher: Publisher,
        redis: aioredis.Redis,
        *,
        content_dir: Path,
        scenario_name: str,
        ready_to_publish: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self._clock = clock
        self._publisher = publisher
        self._redis = redis
        self._content_dir = content_dir
        self._scenario_name = scenario_name
        self._ready_to_publish = ready_to_publish
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._committing: asyncio.Task[None] | None = None
        """The last tick's commit: its frames acknowledged, then its vehicles saved."""
        self._commits = 0
        """Commits not yet done."""
        self.vehicles: dict[str, Vehicle] = {}
        self.rejections: list[Rejection] = []
        """Faults on demand, oldest first; in memory only."""
        self.loaded = asyncio.Event()

    # ------------------------------------------------------------------ component

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="fleet")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        # Let the last ticks' saves land, briefly; what doesn't is redone after a restart.
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(self.flush(), STOP_FLUSH_S)
        if self._committing is not None:
            self._committing.cancel()

    async def check(self) -> bool:
        return self.loaded.is_set()

    async def _run(self) -> None:
        try:
            scids = await asyncio.to_thread(load_scids, self._content_dir, self._scenario_name)
        except ValueError:
            log.exception(
                "Scenario not loaded",
                extra={"event.action": actions.SCENARIO_LOADED, "event.outcome": "failure"},
            )
            return
        await self._clock.wait_known()
        if self._ready_to_publish is not None:
            await self._ready_to_publish()
        await self.load(scids)
        await self.run()

    async def load(self, scids: list[str]) -> None:
        """Read each vehicle from Redis, or create it; catch up to now without old frames."""
        async with self._lock:
            now = self._clock.now()
            for scid in scids:
                record = await retrying("redis", partial(self._read, scid))
                if record:
                    vehicle = Vehicle.from_record(record)
                else:
                    vehicle = Vehicle(scid=scid, as_of=now, changed=True)
                self.vehicles[scid] = vehicle
                await self._send(vehicle, vehicle.run_until(now, quiet_until=now))
                await self._save(vehicle)
        log.info(
            "Scenario loaded",
            extra={
                "event.action": actions.SCENARIO_LOADED,
                "event.outcome": "success",
                "details": {"spacecraft": len(scids)},
            },
        )
        self.loaded.set()

    async def _read(self, scid: str) -> dict[str, str]:
        record: dict[Any, Any] = await self._redis.hgetall(Spacecraft.vehicle(scid))
        return record

    # ------------------------------------------------------------------ time

    async def run(self) -> None:
        """Send frames and apply effects as they fall due, for ever."""
        while True:
            await self.tick()
            due = min(
                (t for v in self.vehicles.values() if (t := v.next_due()) is not None),
                default=None,
            )
            self._wake.clear()
            await self._clock.wait_event(self._wake, due)

    async def tick(self) -> None:
        """Bring every vehicle up to now (design.md §6.6, #18).

        Every frame due is queued for Kafka at once, in order, and every changed vehicle is
        snapshotted; the tick then returns. A commit, one at a time and in tick order, waits
        for the frames' acknowledgements and then saves the snapshots in one pipeline, so a
        slow broker or Redis delays the saves, not the next frames. A vehicle is saved only
        after the frames carrying its acks are acknowledged.
        """
        async with self._lock:
            if self._commits >= MAX_COMMITS:
                await self.flush()
            now = self._clock.now()
            anchor = self._clock.anchor
            due = [(vehicle, vehicle.run_until(now)) for vehicle in self.vehicles.values()]
            if anchor is not None and not anchor.paused:
                for _, frames in due:
                    for frame in frames:
                        metrics.FRAME_LATENESS.observe(
                            max((now - frame.time).total_seconds() / anchor.speed, 0.0)
                        )
            messages = self._messages(due)
            acknowledged: asyncio.Future[None] | None = None
            if messages:
                acknowledged = await retrying(
                    "kafka", partial(self._publisher.queue_many, messages)
                )
                metrics.FRAMES_SENT.inc(len(messages))
            records = self._snapshot(self.vehicles.values())
            if acknowledged is None and not records:
                return
            self._commits += 1
            self._committing = asyncio.create_task(
                self._commit(self._committing, messages, acknowledged, records),
                name="fleet-commit",
            )

    async def _commit(
        self,
        previous: asyncio.Task[None] | None,
        messages: list[Message],
        acknowledged: asyncio.Future[None] | None,
        records: dict[str, dict[str, str]],
    ) -> None:
        try:
            started = time.perf_counter()
            if previous is not None:
                await asyncio.shield(previous)
            if acknowledged is not None:
                try:
                    await acknowledged
                except Exception:
                    # Sent again whole: a frame may arrive twice (at least once).
                    await retrying("kafka", partial(self._publisher.publish_many, messages))
            sent = time.perf_counter()
            await retrying("redis", partial(self._write, records))
            metrics.TICK_SECONDS.labels("send").observe(sent - started)
            metrics.TICK_SECONDS.labels("save").observe(time.perf_counter() - sent)
        finally:
            self._commits -= 1

    async def flush(self) -> None:
        """Wait until every tick so far is committed."""
        committing = self._committing
        if committing is not None:
            await asyncio.shield(committing)

    # ------------------------------------------------------------------ telecommands

    async def handle(self, event: CloudEvent, record: Any) -> None:
        """A ``ground.space-uplink.v1`` record: apply the telecommand, save with the offset."""
        await self.loaded.wait()
        async with self._lock:
            vehicle: Vehicle | None = None
            received = self._receive(event)
            if received is not None:
                vehicle, frames = received
                await self._send(vehicle, frames)
                self._wake.set()
            await self.flush()  # earlier ticks' saves first: they hold older states
            await retrying("redis", lambda: self._save(vehicle, record))

    def _receive(self, event: CloudEvent) -> tuple[Vehicle, list[Frame]] | None:
        if event.type != events.TELECOMMAND_FORWARD:
            return None
        try:
            telecommand = event.data_as(Telecommand)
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
        vehicle = self.vehicles.get(telecommand.scid)
        if vehicle is None:
            metrics.COMMANDS.labels("unknown-scid").inc()
            return None  # design.md §6.4: ignored
        rejection = self._rejection(telecommand.scid, telecommand.command)
        # Received when ground sent it (the event's simulated time), not when this consumer
        # got to it: the hop takes real time, which would be more simulated time the faster
        # the clock runs (TC-51, TC-62). Never before the vehicle's own present.
        received_at = min(max(event.time, vehicle.as_of), self._clock.now())
        ack, frames = vehicle.receive(
            telecommand,
            received_at,
            reject=None if rejection is None else rejection.reason,
        )
        metrics.COMMANDS.labels(ack.result).inc()
        if rejection is not None:
            log.info(
                "Fault applied",
                extra={
                    "event.action": actions.FAULT_APPLIED,
                    "labels": {"scid": telecommand.scid, "execution_id": telecommand.execution_id},
                    "details": {
                        "kind": "reject-command",
                        "fault_id": rejection.fault_id,
                        "command": telecommand.command,
                    },
                },
            )
        # event.reason is a code (logging.md §2): the vehicle's own checks give one; a
        # reject-command fault's reason is free text from whoever posted it (#47).
        reason = ack.reason
        details: dict[str, Any] = {"command": telecommand.command}
        if rejection is not None:
            reason, details["reason"] = REJECTED_BY_FAULT, ack.reason
        log.info(
            "Telecommand received",
            extra={
                "event.action": actions.COMMAND_ACCEPTED
                if ack.result == "accepted"
                else actions.COMMAND_REJECTED,
                "event.outcome": "success" if ack.result == "accepted" else "failure",
                "event.reason": reason,
                "labels": {
                    "scid": telecommand.scid,
                    "execution_id": telecommand.execution_id,
                    "cloudevent_id": event.id,
                },
                "details": details,
            },
        )
        return vehicle, frames

    def _rejection(self, scid: str, command: str) -> Rejection | None:
        """The oldest ``reject-command`` fault for this command, used once."""
        for rejection in self.rejections:
            if rejection.scid == scid and rejection.command == command:
                rejection.remaining -= 1
                if rejection.remaining <= 0:
                    self.rejections.remove(rejection)
                return rejection
        return None

    # ------------------------------------------------------------------ faults (§6.7)

    def reject_command(self, scid: str, command: str, reason: str, count: int = 1) -> str:
        """Reject the next ``count`` commands ``command`` for ``scid``; the fault's ID."""
        if scid not in self.vehicles:
            raise UnknownVehicleError(scid)
        fault_id = str(uuid.uuid4())
        self.rejections.append(Rejection(fault_id, scid, command, reason, count))
        return fault_id

    def clear_faults(self) -> int:
        """Drop the pending ``reject-command`` faults; how many there were. Telemetry values
        set by ``set-telemetry`` stay as they are."""
        count = len(self.rejections)
        self.rejections = []
        return count

    # ------------------------------------------------------------------ API

    def values_now(self, scid: str) -> dict[str, TelemetryValue]:
        vehicle = self.vehicles.get(scid)
        if vehicle is None:
            raise UnknownVehicleError(scid)
        return vehicle.values_at(self._clock.now())

    async def set_values(
        self, scid: str, overrides: dict[str, TelemetryValue]
    ) -> dict[str, TelemetryValue]:
        """Fault injection: set telemetry values now (design.md §6.4, TC-15)."""
        async with self._lock:
            vehicle = self.vehicles.get(scid)
            if vehicle is None:
                raise UnknownVehicleError(scid)
            now = self._clock.now()
            await self._send(vehicle, vehicle.set_values(overrides, now))
            await self.flush()
            await self._save(vehicle)
            return vehicle.frame_values()

    # ------------------------------------------------------------------ I/O

    async def _send(self, vehicle: Vehicle, frames: list[Frame]) -> None:
        """Send one vehicle's frames and wait for them (telecommands, faults, loading)."""
        messages = self._messages([(vehicle, frames)])
        if not messages:
            return
        await retrying("kafka", partial(self._publisher.publish_many, messages))
        metrics.FRAMES_SENT.inc(len(messages))

    @staticmethod
    def _messages(due: Iterable[tuple[Vehicle, list[Frame]]]) -> list[Message]:
        return [
            (
                topics.SPACE_DOWNLINK.name,
                vehicle.scid,
                CloudEvent.build(
                    type=events.TELEMETRY_SEND,
                    source=SERVICE,
                    time=frame.time,
                    subject=vehicle.scid,
                    data=frame.payload,
                ),
            )
            for vehicle, frames in due
            for frame in frames
        ]

    @staticmethod
    def _snapshot(vehicles: Iterable[Vehicle]) -> dict[str, dict[str, str]]:
        """The record of every changed vehicle, now; they count as saved from here on."""
        records = {vehicle.scid: vehicle.to_record() for vehicle in vehicles if vehicle.changed}
        for vehicle in vehicles:
            vehicle.changed = False
        return records

    async def _write(self, records: dict[str, dict[str, str]]) -> None:
        """Save the snapshots in one pipeline."""
        if not records:
            return
        async with self._redis.pipeline(transaction=True) as pipe:
            for scid, record in records.items():
                mapping: dict[Any, Any] = record
                pipe.hset(Spacecraft.vehicle(scid), mapping=mapping)
            await pipe.execute()

    async def _save(self, vehicle: Vehicle | None, record: Any = None) -> None:
        if vehicle is None and record is None:
            return
        if vehicle is not None and record is None and not vehicle.changed:
            return
        async with self._redis.pipeline(transaction=True) as pipe:
            if vehicle is not None:
                mapping: dict[Any, Any] = vehicle.to_record()
                pipe.hset(Spacecraft.vehicle(vehicle.scid), mapping=mapping)
            if record is not None:
                pipe.set(Spacecraft.offset(record.topic, record.partition), str(record.offset))
            await pipe.execute()
        if vehicle is not None:
            vehicle.changed = False


def uplink_consumer(
    bootstrap_servers: str, client_id: str, fleet: Fleet, redis: aioredis.Redis
) -> EventConsumer:
    async def offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return await next_offsets(redis, Spacecraft.offset, topic, partitions)

    return EventConsumer(
        "uplink-consumer",
        bootstrap_servers,
        client_id,
        [topics.SPACE_UPLINK.name],
        fleet.handle,
        auto_offset_reset="latest",
        start_offsets=offsets,
    )
