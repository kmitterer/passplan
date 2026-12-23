"""A consumer's handler failures: rejected, retried or skipped, never an ``error`` line
(TC-56, TC-62) and never a lost event when Redis restarts (TC-46)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import CloudEvent
from pydantic import BaseModel
from redis.exceptions import ConnectionError as RedisConnectionError
from service_kit import kafka

pytestmark = [pytest.mark.req("REQ-905")]


class _Payload(BaseModel):
    n: int


def _record() -> Any:
    event = CloudEvent(
        type="passplan.task.complete.v1",
        source="test",
        time=datetime(2030, 1, 1, tzinfo=UTC),
        data={"n": "not a number"},
    )
    return SimpleNamespace(topic="t.v1", partition=0, offset=3, value=event.to_bytes())


def _consumer(handler: Any) -> kafka.EventConsumer:
    return kafka.EventConsumer("c", "kafka:9092", "test", ["t.v1"], handler)


def _actions(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str | None]]:
    return [(r.levelno, getattr(r, "event.action", None)) for r in caplog.records]


async def test_a_payload_that_does_not_validate_is_rejected_as_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(event: CloudEvent, record: Any) -> None:
        _Payload.model_validate(event.data)

    await _consumer(handler)._handle(_record())
    assert (logging.WARNING, "event-rejected") in _actions(caplog)
    assert all(level < logging.ERROR for level, _ in _actions(caplog))


async def test_a_redis_outage_is_retried_until_the_event_is_handled(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(kafka, "backoff_delays", lambda: iter([0.0] * 10))
    calls: list[int] = []

    async def handler(event: CloudEvent, record: Any) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise RedisConnectionError("Connection refused")

    await _consumer(handler)._handle(_record())
    assert len(calls) == 3
    retries = [a for a in _actions(caplog) if a[1] == "dependency-unavailable"]
    assert retries == [
        (logging.WARNING, "dependency-unavailable"),
        (logging.DEBUG, "dependency-unavailable"),
    ]
    assert all(level < logging.ERROR for level, _ in _actions(caplog))


async def test_a_bug_skips_the_event_with_a_warning_and_its_stack_trace(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(event: CloudEvent, record: Any) -> None:
        raise KeyError("missing")

    await _consumer(handler)._handle(_record())
    (line,) = [r for r in caplog.records if getattr(r, "event.action", None) == "event-ignored"]
    assert line.levelno == logging.WARNING
    assert line.exc_info is not None
