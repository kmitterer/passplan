"""Settings, backoff, Redis keys, the clock follower and the Kafka consumer handler."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from contracts import ClockSet, CloudEvent, events
from redis.asyncio import BlockingConnectionPool
from service_kit import actions, kafka, redis_keys
from service_kit.backoff import backoff_delays, retry_with_backoff
from service_kit.clock import clock_follower
from service_kit.loop_lag import throttled_s, watch_loop_lag
from service_kit.redis_store import MAX_CONNECTIONS, POOL_TIMEOUT_S, RedisStore
from service_kit.settings import RedisSettings, Settings
from simclock import ManualWallClock, SimClock


class TestSettings:
    def test_defaults_and_env(self) -> None:
        settings = Settings.from_env(
            "passplan-executive",
            use_postgres=True,
            environ={
                "KAFKA_BOOTSTRAP_SERVERS": "kafka:9092",
                "REDIS_HOST": "redis",
                "REDIS_PASSWORD": "s3cret",
                "POSTGRES_PASSWORD": "pg-s3cret",
                "SHUTDOWN_DRAIN_S": "3",
                "LOG_LEVEL": "debug",
            },
        )
        assert settings.kafka_bootstrap_servers == "kafka:9092"
        assert settings.http_port == 8080
        assert settings.shutdown_drain_s == 3
        assert settings.redis is not None
        assert settings.redis.username == "passplan-executive"
        assert settings.postgres is not None
        assert settings.postgres.database == "passplan_executive"
        assert settings.postgres.user == "passplan_executive"
        assert "s3cret" not in repr(settings)

    def test_no_redis_or_postgres_unless_asked(self) -> None:
        settings = Settings.from_env("ground", use_redis=False, environ={})
        assert settings.redis is None
        assert settings.postgres is None


def test_backoff_has_full_jitter_and_a_ceiling() -> None:
    delays = backoff_delays(initial_s=0.5, maximum_s=4, rng=random.Random(1))
    values = [next(delays) for _ in range(20)]
    ceilings = [0.5, 1, 2, 4] + [4] * 16
    assert all(0 <= d <= c for d, c in zip(values, ceilings, strict=True))
    assert len(set(values)) == len(values)


async def test_retry_with_backoff_retries_until_success(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("service_kit.backoff.asyncio.sleep", no_sleep)
    attempts: list[int] = []

    async def flaky() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError
        return "ok"

    assert await retry_with_backoff("x", flaky) == "ok"
    assert len(attempts) == 3


class TestRedisKeys:
    def test_patterns(self) -> None:
        assert redis_keys.SimClock.CLOCK_ANCHOR == "sim-clock:clock:anchor"
        assert (
            redis_keys.Executive.contact("c-0000010100000003")
            == "passplan-executive:contact:c-0000010100000003"
        )
        assert (
            redis_keys.Executive.contact_tasks("c-0000000000000001")
            == "passplan-executive:contact:c-0000000000000001:tasks"
        )
        assert redis_keys.Executive.CONTACTS_ACTIVE == "passplan-executive:contacts:active"
        assert (
            redis_keys.Executive.forecast_cache("101") == "passplan-executive:cache:v1:forecast:101"
        )
        assert redis_keys.Ui.spacecraft_status("101") == "passplan-ui:spacecraft:101:status"
        assert redis_keys.Ui.ALERTS_RECENT == "passplan-ui:alerts:recent"
        assert redis_keys.CommandControl.EXECUTIONS_ACTIVE == "command-control:executions:active"
        assert redis_keys.MissionPlanning.spacecraft_activities("7") == (
            "mission-planning:spacecraft:7:activities"
        )
        assert redis_keys.Spacecraft.vehicle("7") == "spacecraft:vehicle:7"
        assert (
            redis_keys.Ground.contact("c-0000000000000001") == "ground:contact:c-0000000000000001"
        )
        assert redis_keys.Ground.SCHEDULES == "ground:schedules"
        assert redis_keys.Ground.CONTACTS_ACQUIRED == "ground:contacts:acquired"
        assert redis_keys.CommandControl.execution("e-1") == "command-control:execution:e-1"
        assert redis_keys.CommandControl.spacecraft_state("7") == (
            "command-control:spacecraft:7:state"
        )
        assert redis_keys.CommandControl.offset("passplan.task.v1", 0) == (
            "command-control:offset:passplan.task.v1:0"
        )
        assert redis_keys.Spacecraft.offset("ground.space-uplink.v1", 1) == (
            "spacecraft:offset:ground.space-uplink.v1:1"
        )
        assert redis_keys.Ground.offset("spacecraft.space-downlink.v1", 2) == (
            "ground:offset:spacecraft.space-downlink.v1:2"
        )
        assert (
            redis_keys.offset("ground", "sim-clock.clock.v1", 2)
            == "ground:offset:sim-clock.clock.v1:2"
        )

    @pytest.mark.parametrize("bad", ["", "a:b", "a*", "a b", "x" * 65, "a\nb", "{1}"])
    def test_ids_are_checked(self, bad: str) -> None:
        with pytest.raises(redis_keys.InvalidKeyPartError):
            redis_keys.Executive.contact(bad)

    def test_unknown_service_and_bad_partition(self) -> None:
        with pytest.raises(redis_keys.InvalidKeyPartError):
            redis_keys.offset("someone-else", "t", 0)
        with pytest.raises(redis_keys.InvalidKeyPartError):
            redis_keys.offset("ground", "t", -1)


@pytest.mark.req("REQ-702")
async def test_clock_follower_applies_anchors_in_order() -> None:
    clock = SimClock(ManualWallClock(datetime(2026, 12, 21, tzinfo=UTC)))
    follower = clock_follower(clock, "127.0.0.1:1", "ground")
    for version, speed in ((1, 10.0), (2, 30.0)):
        payload = ClockSet(
            sim_epoch=datetime(2027, 1, 4, tzinfo=UTC),
            wall_anchor=datetime(2026, 12, 21, tzinfo=UTC),
            speed=speed,
            paused=False,
            clock_version=version,
        )
        event = CloudEvent.build(
            type=events.CLOCK_SET, source="sim-clock", time=payload.sim_epoch, data=payload
        )
        record = SimpleNamespace(
            topic="sim-clock.clock.v1", partition=0, offset=version, value=event.to_bytes()
        )
        await follower._handle(record)
    assert clock.anchor is not None
    assert (clock.anchor.speed, clock.anchor.clock_version) == (30.0, 2)


async def test_consumer_ignores_bad_messages() -> None:
    clock = SimClock(ManualWallClock(datetime(2026, 12, 21, tzinfo=UTC)))
    follower = clock_follower(clock, "127.0.0.1:1", "ground")
    for value in (None, b"not json", b'{"specversion": "1.0"}'):
        record = SimpleNamespace(topic="sim-clock.clock.v1", partition=0, offset=1, value=value)
        await follower._handle(record)
    assert clock.anchor is None


async def test_consumers_and_producers_use_the_latency_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consumers wait at most 20 ms for new events; producers send at once (design §6.6)."""
    seen: dict[str, dict[str, object]] = {}

    class Fake:
        def __init__(self, kind: str, *topics: str, **kwargs: object) -> None:
            seen[kind] = kwargs

        async def start(self) -> None:
            raise ConnectionError("no broker")

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(kafka, "AIOKafkaConsumer", lambda *a, **k: Fake("consumer", *a, **k))
    monkeypatch.setattr(kafka, "AIOKafkaProducer", lambda *a, **k: Fake("producer", *a, **k))

    async def no_retry(name: str, start: object) -> None:
        await start()  # type: ignore[operator]

    monkeypatch.setattr(kafka, "retry_until_started", no_retry)
    consumer = kafka.EventConsumer("c", "127.0.0.1:1", "app", ["t"], lambda e, r: None)  # type: ignore[arg-type, return-value]
    with pytest.raises(ConnectionError):
        await consumer._run()
    producer = kafka.EventProducer("127.0.0.1:1", "app")
    with pytest.raises(ConnectionError):
        await producer._connect()
    assert seen["consumer"]["fetch_max_wait_ms"] == 20
    assert seen["producer"]["linger_ms"] == 0


class QueueingProducer:
    """Queues sends; the test resolves the acknowledgements."""

    def __init__(self) -> None:
        self.queued: list[tuple[str, bytes, asyncio.Future[object]]] = []

    async def send(self, topic: str, value: bytes, key: bytes) -> asyncio.Future[object]:
        future: asyncio.Future[object] = asyncio.get_running_loop().create_future()
        self.queued.append((key.decode(), value, future))
        return future


def frame_event(n: int) -> CloudEvent:
    at = datetime(2027, 1, 4, tzinfo=UTC)
    return CloudEvent.build(
        type=events.CLOCK_SET,
        source="sim-clock",
        time=at,
        subject="clock",
        data=ClockSet(sim_epoch=at, wall_anchor=at, speed=1, paused=False, clock_version=n),
    )


async def test_publish_many_queues_in_order_then_waits_for_every_ack() -> None:
    producer = kafka.EventProducer("127.0.0.1:1", "app")
    fake = QueueingProducer()
    producer._producer = fake  # type: ignore[assignment]
    messages = [
        ("t", "101", frame_event(1)),
        ("t", "102", frame_event(2)),
        ("t", "101", frame_event(3)),
    ]
    publishing = asyncio.ensure_future(producer.publish_many(messages))
    for _ in range(5):
        await asyncio.sleep(0)
    # All three are queued before any acknowledgement, in order.
    assert [
        (key, CloudEvent.from_bytes(value).data["clock_version"]) for key, value, _ in fake.queued
    ] == [
        ("101", 1),
        ("102", 2),
        ("101", 3),
    ]
    assert not publishing.done()
    for _, _, future in fake.queued[:2]:
        future.set_result(None)
    await asyncio.sleep(0)
    assert not publishing.done()
    fake.queued[2][2].set_result(None)
    await publishing


async def test_publish_many_raises_the_first_failure_after_all_acks() -> None:
    producer = kafka.EventProducer("127.0.0.1:1", "app")
    fake = QueueingProducer()
    producer._producer = fake  # type: ignore[assignment]
    publishing = asyncio.ensure_future(
        producer.publish_many([("t", "101", frame_event(1)), ("t", "102", frame_event(2))])
    )
    for _ in range(5):
        await asyncio.sleep(0)
    fake.queued[0][2].set_exception(ConnectionError("broker gone"))
    fake.queued[1][2].set_result(None)
    with pytest.raises(ConnectionError, match="broker gone"):
        await publishing


async def test_loop_lag_is_logged_when_the_loop_was_blocked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A blocking call holds the loop past the threshold: one `event-loop-lag` warning with
    the lag as `event.duration`; short sleeps log nothing (#27)."""
    caplog.set_level(logging.WARNING, logger="service_kit.loop_lag")
    task = asyncio.create_task(watch_loop_lag(interval_s=0.01, threshold_s=0.1))
    await asyncio.sleep(0.05)
    assert not caplog.records
    time.sleep(0.2)  # noqa: ASYNC251 - blocks the loop on purpose
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    lags = [r for r in caplog.records if getattr(r, "event.action", None) == actions.EVENT_LOOP_LAG]
    assert len(lags) == 1
    assert lags[0].levelno == logging.WARNING
    assert getattr(lags[0], "event.duration") > 0.09e9
    assert lags[0].details["gc_ms"] >= 0  # type: ignore[attr-defined]


async def test_loop_lag_says_how_much_of_it_was_garbage_collection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#44: a full collection during the late wake shows in details.gc_ms."""
    caplog.set_level(logging.WARNING, logger="service_kit.loop_lag")
    task = asyncio.create_task(watch_loop_lag(interval_s=0.01, threshold_s=0.1))
    await asyncio.sleep(0.05)
    garbage = [[n] for n in range(300_000)]
    collect_s = 0.0
    while collect_s < 0.15:  # hold the loop in the collector for at least 0.15 s
        began = time.perf_counter()
        gc.collect()
        collect_s += time.perf_counter() - began
    del garbage
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    lags = [r for r in caplog.records if getattr(r, "event.action", None) == actions.EVENT_LOOP_LAG]
    assert len(lags) == 1
    assert lags[0].details["gc_ms"] >= 140  # type: ignore[attr-defined]
    assert lags[0].details["gc_generation"] == 2  # type: ignore[attr-defined]
    assert gc.callbacks == [] or all(  # the monitor removed its callback
        type(c).__name__ != "GcMeter" for c in gc.callbacks
    )


def test_throttling_is_read_from_cgroup_v2_or_v1(tmp_path: Path) -> None:
    v2, v1 = tmp_path / "v2.stat", tmp_path / "v1.stat"
    v2.write_text("usage_usec 10\nnr_throttled 3\nthrottled_usec 250000\n")
    v1.write_text("nr_periods 9\nnr_throttled 3\nthrottled_time 500000000\n")
    assert throttled_s((tmp_path / "none", v2)) == 0.25
    assert throttled_s((v1,)) == 0.5
    assert throttled_s((tmp_path / "none",)) is None


async def test_redis_connections_come_from_a_bounded_blocking_pool() -> None:
    """Issue #40: a burst of commands waits for a free connection instead of opening more
    than MAX_CONNECTIONS (redis-py's default pool allows 100 and then fails)."""
    store = RedisStore(RedisSettings(username="passplan-ui"), "passplan-ui")
    try:
        assert isinstance(store.pool, BlockingConnectionPool)
        assert store.client.connection_pool is store.pool
        assert store.pool.max_connections == MAX_CONNECTIONS == 20
        assert store.pool.timeout == POOL_TIMEOUT_S
        assert store.pool.connection_kwargs["client_name"] == "passplan-ui"
        assert store.pool.connection_kwargs["retry_on_error"]
    finally:
        await store.stop()
