"""Kafka helpers on aiokafka: a reachability probe, a producer and a consumer.

Messages are CloudEvents (structured JSON) with the ``traceparent`` extension, so a trace
follows an event from its producer to its consumers. Every helper starts in the
background and retries with backoff and jitter until Kafka is reachable; after that,
aiokafka reconnects by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, ConsumerRebalanceListener
from aiokafka.client import AIOKafkaClient
from aiokafka.structs import TopicPartition
from contracts import CloudEvent
from opentelemetry import trace
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from service_kit import actions, tracing
from service_kit.backoff import backoff_delays, retry_until_started
from service_kit.metrics import CONSUMER_LAG, EVENTS_CONSUMED, EVENTS_PUBLISHED

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_MS = 5_000
FETCH_MAX_WAIT_MS = 20
"""How long a consumer's fetch waits for new events (real time; design.md §6.6). aiokafka
leaves partitions with buffered records out of the next fetch, so events for them wait
for the fetch in flight: its wait bounds the latency, and at 30x 500 ms is 15 s simulated."""
LINGER_MS = 0
"""Producers send at once (design.md §6.6)."""
INVALID_PAYLOAD = "invalid-payload"
"""``event.reason`` of an ``event-rejected``: the CloudEvent's data doesn't validate."""
TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    RedisConnectionError,
    RedisTimeoutError,
)
"""Handler failures that mean a dependency is away for a moment, not a bad event."""
TOMBSTONE = "tombstone"
"""The ``type`` label of a tombstone in ``events_published_total``."""


class KafkaProbe:
    """Readiness: Kafka answers a metadata request."""

    name = "kafka"

    def __init__(self, bootstrap_servers: str, client_id: str) -> None:
        self._bootstrap = bootstrap_servers
        self._client_id = client_id
        self._client: AIOKafkaClient | None = None
        self._task: asyncio.Task[None] | None = None
        self._connected = False

    async def start(self) -> None:
        self._task = asyncio.create_task(self._connect(), name="kafka-probe")

    async def _connect(self) -> None:
        async def bootstrap() -> None:
            client = AIOKafkaClient(
                bootstrap_servers=self._bootstrap,
                client_id=f"{self._client_id}-probe",
                request_timeout_ms=REQUEST_TIMEOUT_MS,
            )
            try:
                await client.bootstrap()
            except BaseException:
                await client.close()
                raise
            self._client = client

        await retry_until_started("kafka", bootstrap)
        self._connected = True

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._client is not None:
            await self._client.close()

    async def check(self) -> bool:
        if not self._connected or self._client is None:
            return False
        await self._client.fetch_all_metadata()
        return True


class EventProducer:
    """Publishes CloudEvents. ``publish`` raises if Kafka doesn't acknowledge."""

    name = "kafka-producer"

    def __init__(self, bootstrap_servers: str, client_id: str) -> None:
        self._bootstrap = bootstrap_servers
        self._client_id = client_id
        self._producer: AIOKafkaProducer | None = None
        self._task: asyncio.Task[None] | None = None
        self.started = asyncio.Event()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._connect(), name="kafka-producer")

    async def _connect(self) -> None:
        async def start() -> None:
            producer = AIOKafkaProducer(
                bootstrap_servers=self._bootstrap,
                client_id=self._client_id,
                acks="all",
                enable_idempotence=True,
                linger_ms=LINGER_MS,
                request_timeout_ms=REQUEST_TIMEOUT_MS,
            )
            try:
                await producer.start()
            except BaseException:
                await producer.stop()
                raise
            self._producer = producer

        await retry_until_started("kafka-producer", start)
        self.started.set()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._producer is not None:
            await self._producer.stop()

    async def check(self) -> bool:
        return self.started.is_set()

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        """Send ``event`` keyed by ``key`` and wait for the broker's acknowledgement."""
        await self.publish_many([(topic, key, event)])

    async def publish_many(self, messages: Sequence[tuple[str, str, CloudEvent]]) -> None:
        """Send every ``(topic, key, event)`` in order without waiting for each in turn, then
        wait for all the acknowledgements; raises the first failure (design.md §6.6, #18)."""
        await (await self.queue_many(messages))

    async def queue_many(
        self, messages: Sequence[tuple[str, str, CloudEvent]]
    ) -> asyncio.Future[None]:
        """Queue every ``(topic, key, event)`` in order and return at once with a future that
        completes when all are acknowledged, or fails with the first failure.

        The order of events with the same key is kept: they are queued in order, and the
        idempotent producer keeps the order of a partition's batches.
        """
        if self._producer is None:
            raise ConnectionError("Kafka producer not connected")
        parent = tracing.current_traceparent()
        pending: list[tuple[str, asyncio.Future[Any]]] = []
        for topic, key, original in messages:
            event = original
            if event.traceparent is None and parent is not None:
                event = event.model_copy(update={"traceparent": parent})
            sent = await self._producer.send(topic, value=event.to_bytes(), key=key.encode("utf-8"))
            pending.append((event.type, sent))
        return asyncio.ensure_future(_acknowledged(pending))

    async def publish_tombstone(self, topic: str, key: str) -> None:
        """Send a null value for ``key``, so compaction removes the key (design.md §2.2)."""
        if self._producer is None:
            raise ConnectionError("Kafka producer not connected")
        await self._producer.send_and_wait(topic, value=None, key=key.encode("utf-8"))
        EVENTS_PUBLISHED.labels(TOMBSTONE).inc()


Handler = Callable[[CloudEvent, Any], Awaitable[None]]

StartOffsets = Callable[[str, list[int]], Awaitable[dict[int, int]]]
"""``(topic, partitions) -> {partition: next offset}`` for partitions with a saved position."""


class EventConsumer:
    """Consumes CloudEvents from ``topics`` and calls ``handler(event, record)`` for each.

    Three ways to keep the position (design.md §2.2):

    - ``group_id`` set: a consumer group named after the application. The offset is
      committed after the handler returns, so an event whose handling was interrupted is
      delivered again (the handler deduplicates, for example with an ``inbox`` table).
    - ``start_offsets`` set (state in Redis): every partition is assigned to this consumer,
      which starts from the positions that the application saved with its state; partitions
      without one start at ``auto_offset_reset`` (``latest``: from now).
    - neither: every partition is assigned to this consumer and starts at
      ``auto_offset_reset``; nothing is saved (the clock follower).

    The handler runs in a consumer span that continues the event's trace.

    Once its partitions are assigned (and again after a rebalance), the consumer logs
    ``consumer-resumed`` once per topic, with ``labels.topic`` and ``details.offsets``: each
    partition (a string) and the offset of the first event it reads there (design.md §6.8).

    ``caught_up`` is set once the handler has seen every event that was on the assigned
    partitions when the consumer started (with ``start_offsets``), or once it has started
    (the other ways), so an application can hold back work that needs that state first.
    """

    def __init__(
        self,
        name: str,
        bootstrap_servers: str,
        client_id: str,
        topics: Sequence[str],
        handler: Handler,
        *,
        group_id: str | None = None,
        auto_offset_reset: str = "earliest",
        start_offsets: StartOffsets | None = None,
        replay: bool = False,
    ) -> None:
        """``replay``: the consumer has no saved position by design; it reads a compacted
        topic from the beginning at every start to rebuild what it keeps in memory (the
        clock follower, passplan-executive's catalog). It logs ``consumer-replayed`` instead
        of ``consumer-resumed``."""
        if group_id is not None and start_offsets is not None:
            raise ValueError("use a consumer group or saved offsets, not both")
        self.name = name
        self._bootstrap = bootstrap_servers
        self._client_id = client_id
        self._topics = list(topics)
        self._handler = handler
        self._group_id = group_id
        self._auto_offset_reset = auto_offset_reset
        self._start_offsets = start_offsets
        self._replay = replay
        self._consumer: AIOKafkaConsumer | None = None
        self._task: asyncio.Task[None] | None = None
        self.started = asyncio.Event()
        self.caught_up = asyncio.Event()
        self._catch_up: dict[tuple[str, int], int] = {}

    @property
    def topics(self) -> tuple[str, ...]:
        """The topics this consumer reads."""
        return tuple(self._topics)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"consumer-{self.name}")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._consumer is not None:
            await self._consumer.stop()

    async def check(self) -> bool:
        return self.started.is_set()

    async def _run(self) -> None:
        async def start() -> None:
            consumer = AIOKafkaConsumer(
                bootstrap_servers=self._bootstrap,
                client_id=self._client_id,
                group_id=self._group_id,
                enable_auto_commit=False,
                auto_offset_reset=self._auto_offset_reset,
                fetch_max_wait_ms=FETCH_MAX_WAIT_MS,
                request_timeout_ms=REQUEST_TIMEOUT_MS,
            )
            try:
                await consumer.start()
                if self._group_id is not None:
                    consumer.subscribe(self._topics, listener=_ResumeLogger(self.name, consumer))
                else:
                    await self._assign_from_saved(consumer)
            except BaseException:
                await consumer.stop()
                raise
            self._consumer = consumer

        await retry_until_started(self.name, start)
        self.started.set()
        if not self._catch_up:
            self.caught_up.set()
        assert self._consumer is not None
        async for record in self._consumer:
            await self._handle(record)
            if self._group_id is not None:
                await self._commit(record)
            if not self.caught_up.is_set():
                self._note_handled(record)

    def _note_handled(self, record: Any) -> None:
        key = (record.topic, record.partition)
        end = self._catch_up.get(key)
        if end is not None and record.offset + 1 >= end:
            del self._catch_up[key]
            if not self._catch_up:
                self.caught_up.set()

    async def _assign_from_saved(self, consumer: AIOKafkaConsumer) -> None:
        """Assign every partition of the topics, from the saved positions if any, else from
        ``auto_offset_reset``; then log where each starts."""
        # consumer.topics() fetches the metadata but keeps it to itself, and
        # partitions_for_topic() only knows subscribed topics: read the fetched metadata.
        cluster = await consumer._client.fetch_all_metadata()
        assignment: list[TopicPartition] = []
        saved: dict[TopicPartition, int] = {}
        for topic in self._topics:
            partitions = sorted(cluster.partitions_for_topic(topic) or ())
            if not partitions:
                raise LookupError("topic has no partitions yet")
            positions = (
                await self._start_offsets(topic, partitions)
                if self._start_offsets is not None
                else {}
            )
            for partition in partitions:
                tp = TopicPartition(topic, partition)
                assignment.append(tp)
                if partition in positions:
                    saved[tp] = positions[partition]
        consumer.assign(assignment)
        for tp in assignment:
            if tp in saved:
                consumer.seek(tp, saved[tp])
            elif self._auto_offset_reset == "latest":
                await consumer.seek_to_end(tp)
            else:
                await consumer.seek_to_beginning(tp)
        ends = await consumer.end_offsets(assignment)
        starts = {tp: await consumer.position(tp) for tp in assignment}
        self._catch_up = {}
        if self._start_offsets is not None:
            for tp in assignment:
                if ends[tp] > starts[tp]:
                    self._catch_up[(tp.topic, tp.partition)] = ends[tp]
        log_resumed(self.name, starts, replay=self._replay)

    async def _commit(self, record: Any) -> None:
        assert self._consumer is not None
        try:
            await self._consumer.commit(
                {TopicPartition(record.topic, record.partition): record.offset + 1}
            )
        except Exception:
            # The event is delivered again after a restart; handlers deduplicate.
            log.warning(
                "Offset not committed",
                extra={
                    "event.action": actions.OFFSET_NOT_COMMITTED,
                    "event.outcome": "failure",
                    "labels": {"topic": record.topic},
                },
            )

    async def _handle(self, record: Any) -> None:
        tp_lag = None
        if self._consumer is not None:
            highwater = self._consumer.highwater(TopicPartition(record.topic, record.partition))
            if highwater is not None:
                tp_lag = max(highwater - record.offset - 1, 0)
        if tp_lag is not None:
            CONSUMER_LAG.labels(record.topic, str(record.partition)).set(tp_lag)
        if record.value is None:
            return  # tombstone
        try:
            event = CloudEvent.from_bytes(record.value)
        except ValueError:
            log.warning(
                "Event ignored: not a valid CloudEvent",
                extra={
                    "event.action": actions.EVENT_IGNORED,
                    "event.reason": "invalid-envelope",
                    "labels": {"topic": record.topic},
                },
            )
            return
        EVENTS_CONSUMED.labels(event.type).inc()
        carrier = {"traceparent": event.traceparent} if event.traceparent else {}
        with tracing.tracer().start_as_current_span(
            f"consume {record.topic}",
            context=tracing.extract(carrier),
            kind=trace.SpanKind.CONSUMER,
        ):
            labels = {
                "topic": record.topic,
                "cloudevent_id": event.id,
                "cloudevent_type": event.type,
            }
            await self._call_handler(event, record, labels)

    async def _call_handler(self, event: CloudEvent, record: Any, labels: dict[str, str]) -> None:
        """Run the handler. A payload that doesn't validate is rejected (warn). Redis or the
        network away for a moment (a restart, TC-46) doesn't lose the event: it is handled
        again with backoff and jitter until that works; handlers are idempotent (inbox, saved
        offsets). Any other failure is a bug: the event is skipped (warn with the stack
        trace) so that the partition isn't stuck."""
        attempt = 0
        for delay in backoff_delays():
            try:
                await self._handler(event, record)
            except asyncio.CancelledError:
                raise
            except ValidationError:
                log.warning(
                    "Event rejected: its payload doesn't validate",
                    extra={
                        "event.action": actions.EVENT_REJECTED,
                        "event.reason": INVALID_PAYLOAD,
                        "labels": labels,
                    },
                )
            except TRANSIENT_ERRORS as exc:
                attempt += 1
                log.log(
                    logging.WARNING if attempt == 1 else logging.DEBUG,
                    "Event not handled: a dependency is away; trying again",
                    extra={
                        "event.action": actions.DEPENDENCY_UNAVAILABLE,
                        "event.outcome": "failure",
                        "labels": labels,
                        "details": {
                            "dependency": f"{self.name}-handler",
                            "attempt": attempt,
                            "error": type(exc).__name__,
                        },
                    },
                )
                await asyncio.sleep(delay)
                continue
            except Exception:
                log.warning(
                    "Event handler failed; event skipped",
                    exc_info=True,
                    extra={
                        "event.action": actions.EVENT_IGNORED,
                        "event.reason": "handler-failed",
                        "labels": labels,
                    },
                )
            return


def log_resumed(
    consumer_name: str, starts: Mapping[TopicPartition, int], *, replay: bool = False
) -> None:
    """Log ``consumer-resumed`` (``consumer-replayed`` for a consumer that re-reads a
    compacted topic from the beginning by design) once: ``details.offsets`` maps
    ``"<topic>:<partition>"`` to the next offset the consumer reads there (design.md §6.8)."""
    offsets = {
        f"{tp.topic}:{tp.partition}": starts[tp]
        for tp in sorted(starts, key=lambda tp: (tp.topic, tp.partition))
    }
    log.info(
        "Consumer replayed" if replay else "Consumer resumed",
        extra={
            "event.action": actions.CONSUMER_REPLAYED if replay else actions.CONSUMER_RESUMED,
            "details": {"consumer": consumer_name, "offsets": offsets},
        },
    )


class _ResumeLogger(ConsumerRebalanceListener):  # type: ignore[misc]
    """Logs where a consumer group's partitions start, after each assignment."""

    def __init__(self, name: str, consumer: AIOKafkaConsumer) -> None:
        self._name = name
        self._consumer = consumer

    async def on_partitions_revoked(self, revoked: Any) -> None:
        return None

    async def on_partitions_assigned(self, assigned: Any) -> None:
        if not assigned:
            return
        starts: dict[TopicPartition, int] = {}
        try:
            # aiokafka refreshes the committed offsets before it calls this, so position()
            # may be awaited here (see its group coordinator's _on_join_complete).
            async with asyncio.timeout(REQUEST_TIMEOUT_MS / 1000):
                for tp in assigned:
                    starts[tp] = await self._consumer.position(tp)
        except Exception:
            log.warning(
                "Consumer resumed; starting offsets unknown",
                extra={
                    "event.action": actions.CONSUMER_RESUMED,
                    "event.outcome": "unknown",
                    "details": {"consumer": self._name},
                },
            )
            return
        log_resumed(self._name, starts)


async def _acknowledged(pending: Sequence[tuple[str, asyncio.Future[Any]]]) -> None:
    results = await asyncio.gather(*(sent for _, sent in pending), return_exceptions=True)
    failure: BaseException | None = None
    for (event_type, _), result in zip(pending, results, strict=True):
        if isinstance(result, BaseException):
            failure = failure or result
        else:
            EVENTS_PUBLISHED.labels(event_type).inc()
    if failure is not None:
        raise failure
