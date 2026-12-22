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
from collections.abc import Awaitable, Callable, Iterable, Sequence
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

SERVICE = "spacecraft"


class Publisher(Protocol):
    async def publish_many(self, messages: Sequence[tuple[str, str, CloudEvent]]) -> None: ...


class UnknownVehicleError(LookupError):
    """No vehicle with this SCID."""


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
        self.vehicles: dict[str, Vehicle] = {}
        self.loaded = asyncio.Event()

    # ------------------------------------------------------------------ component

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="fleet")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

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
        """Bring every vehicle up to now: send every frame due without waiting for each in
        turn, then save every changed vehicle in one pipeline (design.md §6.6, #18)."""
        async with self._lock:
            now = self._clock.now()
            due = [(vehicle, vehicle.run_until(now)) for vehicle in self.vehicles.values()]
            await self._send_all(due)
            await retrying("redis", partial(self._save_all, self.vehicles.values()))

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
        ack, frames = vehicle.receive(telecommand, self._clock.now())
        metrics.COMMANDS.labels(ack.result).inc()
        log.info(
            "Telecommand received",
            extra={
                "event.action": actions.COMMAND_ACCEPTED
                if ack.result == "accepted"
                else actions.COMMAND_REJECTED,
                "event.outcome": "success" if ack.result == "accepted" else "failure",
                "event.reason": ack.reason,
                "labels": {
                    "scid": telecommand.scid,
                    "execution_id": telecommand.execution_id,
                    "cloudevent_id": event.id,
                },
                "details": {"command": telecommand.command},
            },
        )
        return vehicle, frames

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
            await self._save(vehicle)
            return vehicle.frame_values()

    # ------------------------------------------------------------------ I/O

    async def _send(self, vehicle: Vehicle, frames: list[Frame]) -> None:
        await self._send_all([(vehicle, frames)])

    async def _send_all(self, due: Iterable[tuple[Vehicle, list[Frame]]]) -> None:
        """Send the frames in order, one batch for all vehicles. A failed batch is sent
        again whole, so a frame may arrive twice (at least once, like every event)."""
        messages = [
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
        if not messages:
            return
        await retrying("kafka", partial(self._publisher.publish_many, messages))
        metrics.FRAMES_SENT.inc(len(messages))

    async def _save_all(self, vehicles: Iterable[Vehicle]) -> None:
        """Save every changed vehicle in one pipeline."""
        changed = [vehicle for vehicle in vehicles if vehicle.changed]
        if not changed:
            return
        async with self._redis.pipeline(transaction=True) as pipe:
            for vehicle in changed:
                mapping: dict[Any, Any] = vehicle.to_record()
                pipe.hset(Spacecraft.vehicle(vehicle.scid), mapping=mapping)
            await pipe.execute()
        for vehicle in changed:
            vehicle.changed = False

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
