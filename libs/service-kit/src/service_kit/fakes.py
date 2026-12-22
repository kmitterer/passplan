"""In-memory stand-ins for Redis and the event producer, for unit tests.

Only the commands the applications use. A pipeline queues its commands and applies them
all at ``execute``, like ``MULTI``/``EXEC``.
"""

from __future__ import annotations

import asyncio
import builtins
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from contracts import CloudEvent


class FakeRedis:
    """Strings, hashes, sets, sorted sets and lists with decoded responses; TTLs are only
    recorded."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.sets: dict[str, builtins.set[str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.lists: dict[str, list[str]] = {}
        self.ttls: dict[str, int] = {}
        self.pipelines = 0
        """How many pipelines were executed."""
        self.fail = False
        """Set to make every command raise ``ConnectionError``."""

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    # strings
    async def get(self, name: str) -> str | None:
        self._check()
        return self.strings.get(name)

    async def mget(self, names: list[str]) -> list[str | None]:
        self._check()
        return [self.strings.get(name) for name in names]

    async def set(self, name: str, value: str, ex: int | None = None) -> bool:
        self._check()
        self.strings[name] = value
        if ex is not None:
            self.ttls[name] = ex
        return True

    async def exists(self, *names: str) -> int:
        self._check()
        stores: tuple[Mapping[str, object], ...] = (
            self.strings,
            self.hashes,
            self.sets,
            self.zsets,
            self.lists,
        )
        return sum(any(name in store for store in stores) for name in names)

    # hashes
    async def hgetall(self, name: str) -> dict[str, str]:
        self._check()
        return dict(self.hashes.get(name, {}))

    async def hget(self, name: str, key: str) -> str | None:
        self._check()
        return self.hashes.get(name, {}).get(key)

    async def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | None = None,
        mapping: Mapping[str, str] | None = None,
    ) -> int:
        self._check()
        self._hset(name, key, value, mapping)
        return 1

    def _hset(
        self, name: str, key: str | None, value: str | None, mapping: Mapping[str, str] | None
    ) -> None:
        target = self.hashes.setdefault(name, {})
        if key is not None and value is not None:
            target[key] = value
        if mapping:
            target.update(mapping)

    async def hdel(self, name: str, *keys: str) -> int:
        self._check()
        target = self.hashes.get(name, {})
        return sum(target.pop(key, None) is not None for key in keys)

    # sets
    async def smembers(self, name: str) -> builtins.set[str]:
        self._check()
        return set(self.sets.get(name, set()))

    async def sadd(self, name: str, *values: str) -> int:
        self._check()
        self.sets.setdefault(name, set()).update(values)
        return len(values)

    async def srem(self, name: str, *values: str) -> int:
        self._check()
        self.sets.setdefault(name, set()).difference_update(values)
        return len(values)

    async def scard(self, name: str) -> int:
        self._check()
        return len(self.sets.get(name, set()))

    # sorted sets
    async def zadd(self, name: str, mapping: Mapping[str, float]) -> int:
        self._check()
        self._zadd(name, mapping)
        return len(mapping)

    def _zadd(self, name: str, mapping: Mapping[str, float]) -> None:
        self.zsets.setdefault(name, {}).update({k: float(v) for k, v in mapping.items()})

    async def zrem(self, name: str, *values: str) -> int:
        self._check()
        target = self.zsets.get(name, {})
        return sum(target.pop(value, None) is not None for value in values)

    async def zrange(self, name: str, start: int, end: int) -> list[str]:
        self._check()
        ordered = sorted(self.zsets.get(name, {}).items(), key=lambda item: (item[1], item[0]))
        members = [member for member, _ in ordered]
        return members[start:] if end == -1 else members[start : end + 1]

    async def zrangebyscore(self, name: str, low: float | str, high: float | str) -> list[str]:
        """Members with low <= score <= high; ``(x`` excludes x, ``-inf``/``+inf`` work."""
        self._check()

        def bound(value: float | str) -> tuple[float, bool]:
            text = str(value)
            return (float(text[1:]), True) if text.startswith("(") else (float(text), False)

        (lo, lo_open), (hi, hi_open) = bound(low), bound(high)
        ordered = sorted(self.zsets.get(name, {}).items(), key=lambda item: (item[1], item[0]))
        return [
            member
            for member, score in ordered
            if (score > lo if lo_open else score >= lo) and (score < hi if hi_open else score <= hi)
        ]

    # lists
    async def lpush(self, name: str, *values: str) -> int:
        self._check()
        self._lpush(name, values)
        return len(self.lists[name])

    def _lpush(self, name: str, values: Sequence[str]) -> None:
        target = self.lists.setdefault(name, [])
        for value in values:
            target.insert(0, value)

    async def rpush(self, name: str, *values: str) -> int:
        self._check()
        self.lists.setdefault(name, []).extend(values)
        return len(self.lists[name])

    async def llen(self, name: str) -> int:
        self._check()
        return len(self.lists.get(name, []))

    async def lrange(self, name: str, start: int, end: int) -> list[str]:
        self._check()
        items = self.lists.get(name, [])
        return items[start:] if end == -1 else items[start : end + 1]

    def _ltrim(self, name: str, start: int, end: int) -> None:
        items = self.lists.get(name, [])
        self.lists[name] = items[start:] if end == -1 else items[start : end + 1]

    # keys
    async def expire(self, name: str, seconds: int) -> bool:
        self._check()
        self.ttls[name] = seconds
        return True

    async def delete(self, *names: str) -> int:
        self._check()
        for name in names:
            self.strings.pop(name, None)
            self.hashes.pop(name, None)
            self.sets.pop(name, None)
            self.zsets.pop(name, None)
            self.lists.pop(name, None)
            self.ttls.pop(name, None)
        return len(names)

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)


class FakePipeline:
    """Queues commands; ``execute`` applies them together."""

    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._ops: list[Callable[[], object]] = []

    async def __aenter__(self) -> FakePipeline:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def set(self, name: str, value: str, ex: int | None = None) -> FakePipeline:
        self._ops.append(lambda: self._redis.strings.__setitem__(name, value))
        if ex is not None:
            self.expire(name, ex)
        return self

    def delete(self, *names: str) -> FakePipeline:
        def run() -> None:
            for name in names:
                for store in (
                    self._redis.strings,
                    self._redis.hashes,
                    self._redis.sets,
                    self._redis.zsets,
                    self._redis.lists,
                    self._redis.ttls,
                ):
                    store.pop(name, None)

        self._ops.append(run)
        return self

    def zadd(self, name: str, mapping: Mapping[str, float]) -> FakePipeline:
        self._ops.append(lambda: self._redis._zadd(name, mapping))
        return self

    def zrem(self, name: str, *values: str) -> FakePipeline:
        def run() -> None:
            for value in values:
                self._redis.zsets.get(name, {}).pop(value, None)

        self._ops.append(run)
        return self

    def lpush(self, name: str, *values: str) -> FakePipeline:
        self._ops.append(lambda: self._redis._lpush(name, values))
        return self

    def ltrim(self, name: str, start: int, end: int) -> FakePipeline:
        self._ops.append(lambda: self._redis._ltrim(name, start, end))
        return self

    def hset(
        self,
        name: str,
        key: str | None = None,
        value: str | None = None,
        mapping: Mapping[str, str] | None = None,
    ) -> FakePipeline:
        self._ops.append(lambda: self._redis._hset(name, key, value, mapping))
        return self

    def sadd(self, name: str, *values: str) -> FakePipeline:
        self._ops.append(lambda: self._redis.sets.setdefault(name, set()).update(values))
        return self

    def srem(self, name: str, *values: str) -> FakePipeline:
        self._ops.append(lambda: self._redis.sets.setdefault(name, set()).difference_update(values))
        return self

    def expire(self, name: str, seconds: int) -> FakePipeline:
        self._ops.append(lambda: self._redis.ttls.__setitem__(name, seconds))
        return self

    def persist(self, name: str) -> FakePipeline:
        self._ops.append(lambda: self._redis.ttls.pop(name, None))
        return self

    async def execute(self) -> list[Any]:
        self._redis._check()
        self._redis.pipelines += 1
        results = [op() for op in self._ops]
        return [True if r is None else r for r in results]

    def hgetall(self, name: str) -> FakePipeline:
        self._ops.append(lambda: dict(self._redis.hashes.get(name, {})))
        return self


class Recorder:
    """An event producer that keeps what it was asked to publish."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, CloudEvent]] = []
        self.batches: list[int] = []
        """The size of every ``publish`` (1) or ``publish_many`` call that succeeded."""
        self.fail = 0
        """Make the next ``fail`` calls raise ``ConnectionError``."""
        self.hold: asyncio.Future[None] | None = None
        """Set to make acknowledgements wait for this future."""

    async def publish(self, topic: str, key: str, event: CloudEvent) -> None:
        await self.publish_many([(topic, key, event)])

    async def publish_many(self, messages: Sequence[tuple[str, str, CloudEvent]]) -> None:
        await (await self.queue_many(messages))

    async def queue_many(
        self, messages: Sequence[tuple[str, str, CloudEvent]]
    ) -> asyncio.Future[None]:
        """Records at once; the future is :attr:`hold` if set (the test resolves it), else
        done."""
        if self.fail:
            self.fail -= 1
            raise ConnectionError("kafka down")
        self.sent.extend(messages)
        self.batches.append(len(messages))
        if self.hold is not None:
            return self.hold
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    def types(self) -> list[str]:
        return [event.type for _, _, event in self.sent]

    def of_type(self, event_type: str) -> list[CloudEvent]:
        return [event for _, _, event in self.sent if event.type == event_type]
