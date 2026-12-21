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
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.client import AIOKafkaClient
from aiokafka.structs import TopicPartition
from contracts import CloudEvent
from opentelemetry import trace

from service_kit import actions, tracing
from service_kit.backoff import retry_until_started
from service_kit.metrics import CONSUMER_LAG, EVENTS_CONSUMED, EVENTS_PUBLISHED

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_MS = 5_000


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
        if self._producer is None:
            raise ConnectionError("Kafka producer not connected")
        if event.traceparent is None:
            parent = tracing.current_traceparent()
            if parent is not None:
                event = event.model_copy(update={"traceparent": parent})
        await self._producer.send_and_wait(topic, value=event.to_bytes(), key=key.encode("utf-8"))
        EVENTS_PUBLISHED.labels(event.type).inc()


Handler = Callable[[CloudEvent, Any], Awaitable[None]]


class EventConsumer:
    """Consumes CloudEvents from ``topics`` and calls ``handler(event, record)`` for each.

    ``group_id`` ``None`` reads every partition without a consumer group (as the clock
    follower does); otherwise the group is named after the application (design.md §2.2).
    The handler runs in a consumer span that continues the event's trace.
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
    ) -> None:
        self.name = name
        self._bootstrap = bootstrap_servers
        self._client_id = client_id
        self._topics = list(topics)
        self._handler = handler
        self._group_id = group_id
        self._auto_offset_reset = auto_offset_reset
        self._consumer: AIOKafkaConsumer | None = None
        self._task: asyncio.Task[None] | None = None
        self.started = asyncio.Event()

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
                *self._topics,
                bootstrap_servers=self._bootstrap,
                client_id=self._client_id,
                group_id=self._group_id,
                enable_auto_commit=False,
                auto_offset_reset=self._auto_offset_reset,
                request_timeout_ms=REQUEST_TIMEOUT_MS,
            )
            try:
                await consumer.start()
            except BaseException:
                await consumer.stop()
                raise
            self._consumer = consumer

        await retry_until_started(self.name, start)
        self.started.set()
        assert self._consumer is not None
        async for record in self._consumer:
            await self._handle(record)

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
            try:
                await self._handler(event, record)
            except Exception:
                log.exception(
                    "Event handler failed",
                    extra={
                        "event.action": actions.EVENT_IGNORED,
                        "event.reason": "handler-failed",
                        "labels": {
                            "topic": record.topic,
                            "cloudevent_id": event.id,
                            "cloudevent_type": event.type,
                        },
                    },
                )
