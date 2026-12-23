"""The clock: owns the anchor, keeps it in Redis, publishes it (design.md §3, ADR 0005).

- On start: restore the anchor from Redis; if Redis lost it, from the latest anchor on the
  compacted clock topic (design.md §6.8); else start from the scenario. Save it; publish it.
  Time continues across a restart rather than jumping.
- On each change (speed or pause): re-anchor at the current simulated time, bump
  ``clock_version``, save to Redis, then publish. A change that can't be saved is refused
  and changes nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from aiokafka import AIOKafkaConsumer
from aiokafka.structs import TopicPartition
from contracts import CLOCK_KEY, ClockSet, CloudEvent, events, topics
from contracts.fields import format_time
from redis.asyncio import Redis
from service_kit import actions
from service_kit.backoff import retry_with_backoff
from service_kit.clock import anchor_from_contract, contract_from_anchor
from service_kit.problem import ProblemError
from service_kit.redis_keys import SimClock as Keys
from simclock import CHANGE_DELAY_S, Anchor, SimClock

from sim_clock.scenario import ScenarioClock

log = logging.getLogger(__name__)

SOURCE = "sim-clock"
PUBLISH_TIMEOUT_S = 5.0


class AnchorStore(Protocol):
    """Where the anchor survives a restart."""

    async def load(self) -> Anchor | None: ...

    async def save(self, anchor: Anchor) -> None: ...


class EventPublisher(Protocol):
    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...


def clock_event(anchor: Anchor) -> CloudEvent:
    """The ``sim-clock.clock.set.v1`` event of an anchor; its ``time`` is ``sim_epoch``."""
    return CloudEvent.build(
        type=events.CLOCK_SET,
        source=SOURCE,
        time=anchor.sim_epoch,
        data=contract_from_anchor(anchor),
    )


class ClockService:
    """The anchor's owner. A component: it isn't ready until the anchor is published."""

    name = "clock-publisher"

    def __init__(
        self,
        clock: SimClock,
        store: AnchorStore,
        publisher: EventPublisher,
        initial: Callable[[], ScenarioClock],
        recover: Callable[[], Awaitable[Anchor | None]] | None = None,
    ) -> None:
        self.clock = clock
        self._recover = recover
        self._store = store
        self._publisher = publisher
        self._initial = initial
        self._current: Anchor | None = None
        self._published_version = 0
        self._lock = asyncio.Lock()
        self._init_task: asyncio.Task[None] | None = None
        self._republish_task: asyncio.Task[None] | None = None

    @property
    def current(self) -> Anchor | None:
        return self._current

    # ---------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        self._init_task = asyncio.create_task(self.initialise(), name="clock-init")

    async def stop(self) -> None:
        for task in (self._init_task, self._republish_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def check(self) -> bool:
        anchor = self._current
        return anchor is not None and self._published_version == anchor.clock_version

    async def initialise(self) -> None:
        """Restore or create the anchor, then publish it, retrying until both succeed."""
        async with self._lock:
            anchor = await self._restored()
            if anchor is None:
                scenario = self._initial()
                anchor = on_the_wire(
                    Anchor(
                        sim_epoch=scenario.start_time,
                        wall_anchor=self.clock.wall.now(),
                        speed=scenario.speed,
                        paused=scenario.paused,
                        clock_version=1,
                    )
                )
                started = anchor
                await retry_with_backoff("redis", lambda: self._store.save(started))
                log.info(
                    "Clock started from the scenario",
                    extra={"event.action": actions.CLOCK_SET, "details": _details(anchor)},
                )
            self._current = anchor
            self.clock.set_anchor(anchor)
        await retry_with_backoff("kafka", self._publish_latest)

    async def _restored(self) -> Anchor | None:
        """The anchor saved in Redis; if Redis lost it, the latest on the clock topic (saved
        to Redis again); ``None`` when neither has one."""
        anchor = await retry_with_backoff("redis", self._store.load)
        if anchor is not None:
            log.info(
                "Clock restored",
                extra={"event.action": actions.CLOCK_RESTORED, "details": _details(anchor)},
            )
            return anchor
        if self._recover is None:
            return None
        recovered = await retry_with_backoff("kafka", self._recover)
        if recovered is None:
            return None
        await retry_with_backoff("redis", lambda: self._store.save(recovered))
        log.warning(
            "Clock anchor missing in Redis; recovered from the clock topic",
            extra={"event.action": actions.CLOCK_RECOVERED, "details": _details(recovered)},
        )
        return recovered

    async def change(self, *, speed: float | None, paused: bool | None) -> Anchor:
        """Make a speed or pause change and return the new anchor. It takes effect
        ``CHANGE_DELAY_S`` (250 ms real) from now, in every application at once (design.md
        §3); until then ``GET /v1/clock`` shows the old one.

        A change to what the latest anchor already says changes nothing: it returns that
        anchor, so a repeated or restoring PUT doesn't land 250 ms later as a new version."""
        if self._current is None:
            raise ProblemError(503, "clock-unknown", "The clock hasn't started yet")
        async with self._lock:
            current = self._current
            assert current is not None
            if (speed is None or speed == current.speed) and (
                paused is None or paused == current.paused
            ):
                return current
            # The wall time to the millisecond first, so sim_epoch matches the wire's wall_anchor.
            wall_now = self.clock.wall.now()
            wall_now = wall_now.replace(microsecond=wall_now.microsecond // 1000 * 1000)
            new = on_the_wire(
                current.reanchor(wall_now, speed=speed, paused=paused, delay_s=CHANGE_DELAY_S)
            )
            try:
                await self._store.save(new)
            except Exception as exc:
                log.warning(
                    "Clock change refused: the anchor could not be saved",
                    extra={
                        "event.action": actions.CLOCK_SET,
                        "event.outcome": "failure",
                        "event.reason": "redis-unavailable",
                    },
                )
                raise ProblemError(
                    503, "clock-not-saved", "Redis is unavailable; the clock is unchanged"
                ) from exc
            self._current = new
            self.clock.set_anchor(new)
            log.info(
                "Clock set",
                extra={
                    "event.action": actions.CLOCK_SET,
                    "event.outcome": "success",
                    "details": _details(new),
                },
            )
            try:
                async with asyncio.timeout(PUBLISH_TIMEOUT_S):
                    await self._publish(new)
            except Exception as exc:
                self._republish_later()
                raise ProblemError(
                    503,
                    "clock-not-published",
                    "The clock changed, but Kafka is unavailable; publishing is retried",
                ) from exc
            return new

    # ---------------------------------------------------------------- publishing

    async def _publish(self, anchor: Anchor) -> None:
        await self._publisher.publish(topics.CLOCK.name, CLOCK_KEY, clock_event(anchor))
        self._published_version = max(self._published_version, anchor.clock_version)

    def _republish_later(self) -> None:
        if self._republish_task is not None and not self._republish_task.done():
            return

        self._republish_task = asyncio.create_task(
            retry_with_backoff("kafka", self._publish_latest), name="clock-republish"
        )

    async def _publish_latest(self) -> None:
        anchor = self._current
        if anchor is not None and self._published_version < anchor.clock_version:
            await self._publish(anchor)


def on_the_wire(anchor: Anchor) -> Anchor:
    """The anchor as every other application will read it (times to the millisecond)."""
    return anchor_from_contract(contract_from_anchor(anchor))


def _details(anchor: Anchor) -> dict[str, object]:
    return {
        "speed": anchor.speed,
        "paused": anchor.paused,
        "clock_version": anchor.clock_version,
        "wall_anchor": format_time(anchor.wall_anchor),
    }


def topic_recovery(bootstrap_servers: str) -> Callable[[], Awaitable[Anchor | None]]:
    """Reads the latest anchor from the compacted ``sim-clock.clock.v1`` topic (the last
    record of each partition; the highest ``clock_version`` wins), or ``None`` if it is empty."""

    async def latest() -> Anchor | None:
        consumer = AIOKafkaConsumer(
            bootstrap_servers=bootstrap_servers,
            client_id=f"{SOURCE}-recovery",
            enable_auto_commit=False,
            request_timeout_ms=int(PUBLISH_TIMEOUT_S * 1000),
        )
        await consumer.start()
        try:
            cluster = await consumer._client.fetch_all_metadata()
            partitions = sorted(cluster.partitions_for_topic(topics.CLOCK.name) or ())
            if not partitions:
                raise LookupError("clock topic has no partitions yet")
            tps = [TopicPartition(topics.CLOCK.name, p) for p in partitions]
            consumer.assign(tps)
            ends = await consumer.end_offsets(tps)
            best: Anchor | None = None
            for tp in tps:
                if ends[tp] == 0:
                    continue
                consumer.seek(tp, ends[tp] - 1)
                async with asyncio.timeout(PUBLISH_TIMEOUT_S):
                    while await consumer.position(tp) < ends[tp]:
                        batch = await consumer.getmany(tp, timeout_ms=500)
                        for record in batch.get(tp, []):
                            anchor = _anchor_of(record.value)
                            if anchor is not None and (
                                best is None or anchor.clock_version > best.clock_version
                            ):
                                best = anchor
            return best
        finally:
            await consumer.stop()

    return latest


def _anchor_of(value: bytes | None) -> Anchor | None:
    if value is None:
        return None
    try:
        event = CloudEvent.from_bytes(value)
        if event.type != events.CLOCK_SET:
            return None
        return anchor_from_contract(event.data_as(ClockSet))
    except ValueError:
        return None


class RedisAnchorStore:
    """The anchor as a hash at ``sim-clock:clock:anchor`` (redis-keys.md §6)."""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def load(self) -> Anchor | None:
        raw = await self._client.hgetall(Keys.CLOCK_ANCHOR)
        if not raw:
            return None
        payload = ClockSet.from_wire(
            {
                "sim_epoch": raw["sim_epoch"],
                "wall_anchor": raw["wall_anchor"],
                "speed": float(raw["speed"]),
                "paused": raw["paused"] == "true",
                "clock_version": int(raw["clock_version"]),
            }
        )
        return anchor_from_contract(payload)

    async def save(self, anchor: Anchor) -> None:
        wire = contract_from_anchor(anchor).to_wire()
        await self._client.hset(
            Keys.CLOCK_ANCHOR,
            mapping={
                "sim_epoch": wire["sim_epoch"],
                "wall_anchor": wire["wall_anchor"],
                "speed": repr(float(anchor.speed)),
                "paused": "true" if anchor.paused else "false",
                "clock_version": str(anchor.clock_version),
            },
        )
