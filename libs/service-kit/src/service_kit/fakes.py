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
    """Strings, hashes and sets with decoded responses; TTLs are only recorded."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.sets: dict[str, builtins.set[str]] = {}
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

    async def set(self, name: str, value: str) -> bool:
        self._check()
        self.strings[name] = value
        return True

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

    def set(self, name: str, value: str) -> FakePipeline:
        self._ops.append(lambda: self._redis.strings.__setitem__(name, value))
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
        for op in self._ops:
            op()
        return [True] * len(self._ops)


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
