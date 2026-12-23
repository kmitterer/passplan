"""The outbox relay's batches and hold, and a consumer's ``caught_up``."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import CloudEvent
from service_kit import kafka
from service_kit.outbox import OutboxRelay


def _event(n: int) -> CloudEvent:
    return CloudEvent(
        type="passplan.task.complete.v1",
        source="test",
        time=datetime(2030, 1, 1, tzinfo=UTC),
        data={"n": n},
    )


class FakeConnection:
    def __init__(self, db: FakeDatabase) -> None:
        self.db = db

    async def execute(self, statement: Any, params: dict[str, Any]) -> Any:
        sql = str(statement)
        if sql.startswith("SELECT"):
            rows = [r for r in self.db.rows if r.seq not in self.db.sent][: params["limit"]]
            return SimpleNamespace(all=lambda: rows)
        self.db.updates.append(list(params["seqs"]))
        self.db.sent.update(params["seqs"])
        return None

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeDatabase:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows
        self.sent: set[int] = set()
        self.updates: list[list[int]] = []
        self.engine = self
        self.migrated = asyncio.Event()

    def connect(self) -> FakeConnection:
        return FakeConnection(self)

    def begin(self) -> FakeConnection:
        return FakeConnection(self)


class FakePublisher:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        self.calls.append(("one", key))

    async def publish_many(self, messages: Sequence[tuple[str, str, CloudEvent]]) -> None:
        self.calls.append(("many", [key for _, key, _ in messages]))

    async def publish_tombstone(self, topic: str, key: str) -> None:
        self.calls.append(("tombstone", key))


async def _ignore(event: CloudEvent, record: Any) -> None:
    return None


def _row(seq: int, key: str, payload: Any) -> SimpleNamespace:
    return SimpleNamespace(seq=seq, topic="t", message_key=key, payload=payload)


async def test_relay_publishes_a_batch_together_and_marks_it_sent_once() -> None:
    db = FakeDatabase(
        [
            _row(1, "a", json.dumps(_event(1).to_wire())),
            _row(2, "b", _event(2).to_wire()),
            _row(3, "c", None),
            _row(4, "d", _event(4).to_wire()),
        ]
    )
    publisher = FakePublisher()
    relay = OutboxRelay(db, publisher, poll_interval_s=0.02)  # type: ignore[arg-type]
    assert await relay.publish_pending() == 4
    assert publisher.calls == [("many", ["a", "b"]), ("tombstone", "c"), ("many", ["d"])]
    assert db.updates == [[1, 2, 3, 4]]
    assert await relay.publish_pending() == 0


async def test_held_relay_publishes_nothing_until_released() -> None:
    db = FakeDatabase([_row(1, "a", _event(1).to_wire())])
    publisher = FakePublisher()
    relay = OutboxRelay(db, publisher)  # type: ignore[arg-type]
    relay.hold()
    assert await relay.publish_pending() == 0
    assert publisher.calls == []
    relay.release()
    assert await relay.publish_pending() == 1


def test_consumer_is_caught_up_after_the_last_event_present_at_start() -> None:
    consumer = kafka.EventConsumer("c", "127.0.0.1:1", "app", ["t"], _ignore)
    consumer._catch_up = {("t", 0): 3, ("t", 1): 1}
    consumer._note_handled(SimpleNamespace(topic="t", partition=0, offset=1))
    assert not consumer.caught_up.is_set()
    consumer._note_handled(SimpleNamespace(topic="t", partition=1, offset=0))
    assert not consumer.caught_up.is_set()
    consumer._note_handled(SimpleNamespace(topic="t", partition=0, offset=2))
    assert consumer.caught_up.is_set()


@pytest.mark.parametrize("saved", [False, True])
async def test_consumer_with_nothing_to_catch_up_is_caught_up_at_start(
    monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    class Fake:
        def __init__(self, *topics: str, **kwargs: object) -> None:
            self._client = SimpleNamespace(fetch_all_metadata=self._metadata)

        async def _metadata(self) -> Any:
            return SimpleNamespace(partitions_for_topic=lambda topic: {0})

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        def assign(self, tps: object) -> None:
            pass

        def seek(self, tp: object, offset: int) -> None:
            pass

        async def seek_to_beginning(self, tp: object) -> None:
            pass

        async def end_offsets(self, tps: list[Any]) -> dict[Any, int]:
            return dict.fromkeys(tps, 5)

        async def position(self, tp: object) -> int:
            return 5

        def __aiter__(self) -> Fake:
            return self

        async def __anext__(self) -> Any:
            raise StopAsyncIteration

    monkeypatch.setattr(kafka, "AIOKafkaConsumer", Fake)

    async def no_retry(name: str, start: Any) -> None:
        await start()

    monkeypatch.setattr(kafka, "retry_until_started", no_retry)

    async def offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return {0: 5} if saved else {}

    consumer = kafka.EventConsumer(
        "c",
        "127.0.0.1:1",
        "app",
        ["t"],
        _ignore,
        start_offsets=offsets,
    )
    await consumer._run()
    assert consumer.caught_up.is_set()
