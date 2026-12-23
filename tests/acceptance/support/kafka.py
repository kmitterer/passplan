"""Kafka seen from outside, on the external listener (design.md §10.1, port 19092).

- `read_topic` reads a whole topic, from the beginning to the end offsets it finds when it
  starts (for compacted topics: the latest value per key, the history while not compacted).
- `Tap` starts at the current end of some topics and keeps every record that arrives after
  it, in a background thread, with the host time it arrived. Tests start a tap *before*
  they act, so nothing published in response can be missed.
- `publish` sends one CloudEvent as a stand-in producer would (marked in each test).
- `envelope_problems` checks the CloudEvents envelope of design.md §2.1 and §2.4.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

from support import config
from support.clock import RFC3339_MS_Z


@dataclass
class Record:
    topic: str
    partition: int
    offset: int
    key: str | None
    value: dict[str, Any] | None  # the parsed CloudEvent; None for a tombstone
    raw_value: bytes | None
    timestamp_ms: int
    received_mono: float  # host time.monotonic() when the test saw it

    @property
    def tombstone(self) -> bool:
        return self.raw_value is None

    @property
    def type(self) -> str | None:
        return None if self.value is None else self.value.get("type")

    @property
    def data(self) -> dict[str, Any]:
        if self.value is None:
            return {}
        data = self.value.get("data")
        return data if isinstance(data, dict) else {}

    def describe(self) -> str:
        what = "tombstone" if self.tombstone else self.type
        return f"{self.topic}[{self.partition}]@{self.offset} key={self.key} {what}"


def _to_record(rec: Any, received: float) -> Record:
    value: dict[str, Any] | None = None
    if rec.value is not None:
        try:
            parsed = json.loads(rec.value)
            value = parsed if isinstance(parsed, dict) else {"_not_an_object": parsed}
        except (ValueError, UnicodeDecodeError):
            value = {"_not_json": True}
    return Record(
        topic=rec.topic,
        partition=rec.partition,
        offset=rec.offset,
        key=rec.key.decode("utf-8", "replace") if rec.key is not None else None,
        value=value,
        raw_value=rec.value,
        timestamp_ms=rec.timestamp,
        received_mono=received,
    )


async def _partitions(consumer: AIOKafkaConsumer, topics: list[str]) -> list[TopicPartition]:
    # consumer.topics() fetches metadata into a copy, so partitions_for_topic() on the consumer
    # stays empty for unassigned topics; read the partitions from the fetched metadata.
    cluster = await consumer._client.fetch_all_metadata()
    tps: list[TopicPartition] = []
    for topic in topics:
        parts = cluster.partitions_for_topic(topic)
        if not parts:
            raise RuntimeError(f"topic {topic} does not exist (kafka-init creates every topic)")
        tps += [TopicPartition(topic, p) for p in sorted(parts)]
    return tps


def _consumer() -> AIOKafkaConsumer:
    return AIOKafkaConsumer(
        bootstrap_servers=config.KAFKA_BOOTSTRAP,
        group_id=None,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )


async def _read_topic(topic: str, timeout_s: float) -> list[Record]:
    consumer = _consumer()
    await consumer.start()
    try:
        tps = await _partitions(consumer, [topic])
        consumer.assign(tps)
        await consumer.seek_to_beginning(*tps)
        end = await consumer.end_offsets(tps)
        out: list[Record] = []
        deadline = time.monotonic() + timeout_s
        while any([await consumer.position(tp) < end[tp] for tp in tps]):
            if time.monotonic() > deadline:
                raise TimeoutError(f"reading {topic} took longer than {timeout_s} s")
            batch = await consumer.getmany(timeout_ms=500)
            now = time.monotonic()
            for tp, records in batch.items():
                out += [_to_record(r, now) for r in records if r.offset < end[tp]]
        out.sort(key=lambda r: (r.timestamp_ms, r.partition, r.offset))
        return out
    finally:
        await consumer.stop()


def read_topic(topic: str, timeout_s: float = 60.0) -> list[Record]:
    """Every record now on the topic, ordered by Kafka timestamp."""
    return asyncio.run(_read_topic(topic, timeout_s))


def latest_by_key(records: list[Record]) -> dict[str, Record]:
    """The last record of each key (per partition order), as a compacted topic means it."""
    latest: dict[str, Record] = {}
    for rec in sorted(records, key=lambda r: (r.partition, r.offset)):
        if rec.key is not None:
            latest[rec.key] = rec
    return latest


class Tap:
    """Collects every record that arrives on `topics` after `start()` returns."""

    def __init__(self, *topics: str) -> None:
        self.topics = list(topics)
        self._records: list[Record] = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Tap:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self, timeout_s: float = 30.0) -> None:
        self._thread.start()
        if not self._ready.wait(timeout_s):
            self.close()
            raise RuntimeError(f"Kafka tap on {self.topics} not ready within {timeout_s} s")
        if self._error is not None:
            raise RuntimeError(f"Kafka tap on {self.topics} failed: {self._error!r}")

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=15)

    def _run(self) -> None:
        try:
            asyncio.run(self._consume())
        except BaseException as exc:  # reported to the test through start() or records()
            self._error = exc
            self._ready.set()

    async def _consume(self) -> None:
        consumer = _consumer()
        await consumer.start()
        try:
            tps = await _partitions(consumer, self.topics)
            consumer.assign(tps)
            end = await consumer.end_offsets(tps)
            for tp in tps:
                consumer.seek(tp, end[tp])
            for tp in tps:  # make the positions take effect before saying we're ready
                await consumer.position(tp)
            self._ready.set()
            while not self._stop.is_set():
                batch = await consumer.getmany(timeout_ms=200)
                now = time.monotonic()
                fresh = [_to_record(r, now) for records in batch.values() for r in records]
                if fresh:
                    with self._lock:
                        self._records += fresh
        finally:
            await consumer.stop()

    def records(self, predicate: Callable[[Record], bool] | None = None) -> list[Record]:
        if self._error is not None:
            raise RuntimeError(f"Kafka tap on {self.topics} failed: {self._error!r}")
        with self._lock:
            recs = list(self._records)
        return [r for r in recs if predicate is None or predicate(r)]

    def wait_for(
        self, predicate: Callable[[Record], bool], timeout_s: float, count: int = 1
    ) -> list[Record]:
        """Wait until `count` matching records have arrived; return the matches so far (fewer
        than `count` if the time ran out)."""
        deadline = time.monotonic() + timeout_s
        while True:
            found = self.records(predicate)
            if len(found) >= count or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def first(self, predicate: Callable[[Record], bool], timeout_s: float) -> Record | None:
        found = self.wait_for(predicate, timeout_s)
        return found[0] if found else None


async def _publish(topic: str, key: str, value: dict[str, Any]) -> tuple[int, int]:
    producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP, acks="all")
    await producer.start()
    try:
        meta = await producer.send_and_wait(
            topic, value=json.dumps(value).encode("utf-8"), key=key.encode("utf-8")
        )
        return meta.partition, meta.offset
    finally:
        await producer.stop()


def publish(topic: str, key: str, value: dict[str, Any]) -> tuple[int, int]:
    """Publish one event (a stand-in producer). Returns (partition, offset)."""
    return asyncio.run(_publish(topic, key, value))


async def _publish_many(
    topic: str, items: list[tuple[str, dict[str, Any]]], gap_s: float
) -> list[tuple[int, int]]:
    producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP, acks="all")
    await producer.start()
    try:
        out: list[tuple[int, int]] = []
        for i, (key, value) in enumerate(items):
            if i and gap_s > 0:
                await asyncio.sleep(gap_s)
            meta = await producer.send_and_wait(
                topic, value=json.dumps(value).encode("utf-8"), key=key.encode("utf-8")
            )
            out.append((meta.partition, meta.offset))
        return out
    finally:
        await producer.stop()


def publish_many(
    topic: str, items: list[tuple[str, dict[str, Any]]], gap_s: float = 0.0
) -> list[tuple[int, int]]:
    """Publish several events in order from one producer, each acknowledged before the next
    is sent (`gap_s` real seconds apart). Events with the same key land on one partition in
    this order. Returns (partition, offset) of each."""
    return asyncio.run(_publish_many(topic, items, gap_s))


def publish_raw(topic: str, key: str, payload: bytes) -> tuple[int, int]:
    """Publish bytes that need not be a valid event (to check that invalid events are
    skipped)."""

    async def run() -> tuple[int, int]:
        producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP, acks="all")
        await producer.start()
        try:
            meta = await producer.send_and_wait(topic, value=payload, key=key.encode("utf-8"))
            return meta.partition, meta.offset
        finally:
            await producer.stop()

    return asyncio.run(run())


def cloudevent(
    type_: str,
    source: str,
    data: dict[str, Any],
    time_text: str,
    subject: str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """A CloudEvents 1.0 envelope as design.md §2.1 describes it."""
    event: dict[str, Any] = {
        "specversion": "1.0",
        "id": event_id or str(uuid.uuid4()),
        "source": source,
        "type": type_,
        "time": time_text,
        "datacontenttype": "application/json",
        "traceparent": f"00-{uuid.uuid4().hex}-{uuid.uuid4().hex[:16]}-01",
        "data": data,
    }
    if subject is not None:
        event["subject"] = subject
    return event


def _nulls(obj: Any, path: str) -> list[str]:
    if obj is None:
        return [path]
    if isinstance(obj, dict):
        return [p for k, v in obj.items() for p in _nulls(v, f"{path}.{k}")]
    if isinstance(obj, list):
        return [p for i, v in enumerate(obj) for p in _nulls(v, f"{path}[{i}]")]
    return []


def envelope_problems(
    rec: Record,
    *,
    type_: str,
    source: str,
    key: str,
    subject: str | None = None,
) -> list[str]:
    """Problems with a record's CloudEvents envelope (design.md §2.1, §2.4)."""
    where = rec.describe()
    if rec.value is None:
        return [f"{where}: tombstone where an event was expected"]
    ev = rec.value
    problems: list[str] = []
    if rec.key != key:
        problems.append(f"{where}: Kafka key {rec.key!r}, expected {key!r}")
    if ev.get("specversion") != "1.0":
        problems.append(f"{where}: specversion {ev.get('specversion')!r}, expected '1.0'")
    try:
        uuid.UUID(str(ev.get("id")))
    except ValueError:
        problems.append(f"{where}: id {ev.get('id')!r} is not a UUID")
    if ev.get("source") != source:
        problems.append(f"{where}: source {ev.get('source')!r}, expected {source!r}")
    if ev.get("type") != type_:
        problems.append(f"{where}: type {ev.get('type')!r}, expected {type_!r}")
    if not RFC3339_MS_Z.match(str(ev.get("time"))):
        problems.append(f"{where}: time {ev.get('time')!r} is not RFC 3339 UTC with Z and ms")
    if subject is not None and ev.get("subject") != subject:
        problems.append(f"{where}: subject {ev.get('subject')!r}, expected {subject!r}")
    if ev.get("datacontenttype") != "application/json":
        problems.append(f"{where}: datacontenttype {ev.get('datacontenttype')!r}")
    if not isinstance(ev.get("data"), dict):
        problems.append(f"{where}: data is not a JSON object")
    else:
        problems += [
            f"{where}: {p} is null (optional fields are left out, design.md §2.4)"
            for p in _nulls(ev["data"], "data")
        ]
    return problems


class Ticker:
    """Publishes `make()` on `topic` with `key` every `period_real_s`, from one producer in a
    background thread, while active (a stand-in producer that keeps sending, such as
    command-control's telemetry reports). `make` returning None skips a tick."""

    def __init__(
        self,
        topic: str,
        key: str,
        make: Callable[[], dict[str, Any] | None],
        period_real_s: float = 0.1,
    ) -> None:
        self.topic, self.key, self.make, self.period = topic, key, make, period_real_s
        self.sent = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Ticker:
        self._thread.start()
        if not self._ready.wait(30) or self._error is not None:
            self.close()
            raise RuntimeError(f"ticker on {self.topic} did not start: {self._error!r}")
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
        if self._error is not None and exc[0] is None:
            raise AssertionError(f"ticker on {self.topic} failed: {self._error!r}")

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=15)

    def _run(self) -> None:
        try:
            asyncio.run(self._tick())
        except BaseException as exc:  # reported in __enter__ or __exit__
            self._error = exc
            self._ready.set()

    async def _tick(self) -> None:
        producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP, acks="all")
        await producer.start()
        try:
            self._ready.set()
            while not self._stop.is_set():
                started = time.monotonic()
                event = await asyncio.to_thread(self.make)
                if event is not None:
                    await producer.send_and_wait(
                        self.topic,
                        value=json.dumps(event).encode("utf-8"),
                        key=self.key.encode("utf-8"),
                    )
                    self.sent += 1
                left = self.period - (time.monotonic() - started)
                if left > 0:
                    await asyncio.sleep(left)
        finally:
            await producer.stop()


class Echo:
    """Delivers every record on `topics` that `pred` accepts a second time, at once: the same
    topic, key and bytes, so the same CloudEvent `id` (at-least-once delivery, TC-48). Its
    own copies are recognised by (topic, CloudEvent id) and not echoed again. `echoed` counts
    the copies sent."""

    def __init__(self, *topics: str, pred: Callable[[Record], bool]) -> None:
        self.topics = list(topics)
        self.pred = pred
        self.echoed = 0
        self._seen: set[tuple[str, str]] = set()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> Echo:
        self._thread.start()
        if not self._ready.wait(30) or self._error is not None:
            self.close()
            raise RuntimeError(f"echo on {self.topics} did not start: {self._error!r}")
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
        if self._error is not None and exc[0] is None:
            raise AssertionError(f"echo on {self.topics} failed: {self._error!r}")

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=15)

    def _run(self) -> None:
        try:
            asyncio.run(self._echo())
        except BaseException as exc:  # reported in __enter__ or __exit__
            self._error = exc
            self._ready.set()

    async def _echo(self) -> None:
        consumer = _consumer()
        producer = AIOKafkaProducer(bootstrap_servers=config.KAFKA_BOOTSTRAP, acks="all")
        await consumer.start()
        await producer.start()
        try:
            tps = await _partitions(consumer, self.topics)
            consumer.assign(tps)
            end = await consumer.end_offsets(tps)
            for tp in tps:
                consumer.seek(tp, end[tp])
            for tp in tps:
                await consumer.position(tp)
            self._ready.set()
            while not self._stop.is_set():
                batch = await consumer.getmany(timeout_ms=100)
                now = time.monotonic()
                for records in batch.values():
                    for raw in records:
                        rec = _to_record(raw, now)
                        if rec.value is None or not self.pred(rec):
                            continue
                        ident = (rec.topic, str(rec.value.get("id")))
                        if ident in self._seen:
                            continue  # our own copy
                        self._seen.add(ident)
                        await producer.send_and_wait(rec.topic, value=raw.value, key=raw.key)
                        self.echoed += 1
        finally:
            await consumer.stop()
            await producer.stop()
