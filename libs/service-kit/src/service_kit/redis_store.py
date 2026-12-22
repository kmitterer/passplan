"""Redis connection for one application, as its own ACL user (ADR 0008).

Keys come only from :mod:`service_kit.redis_keys`.
"""

from __future__ import annotations

from collections.abc import Callable

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialWithJitterBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from service_kit.settings import RedisSettings

TIMEOUT_S = 2.0


class RedisStore:
    """A Redis client. Commands retry briefly with backoff and jitter on connection errors."""

    name = "redis"

    def __init__(self, settings: RedisSettings, client_name: str) -> None:
        self.client: aioredis.Redis = aioredis.Redis(
            host=settings.host,
            port=settings.port,
            username=settings.username,
            password=settings.password.get_secret_value() if settings.password else None,
            client_name=client_name,
            socket_timeout=TIMEOUT_S,
            socket_connect_timeout=TIMEOUT_S,
            health_check_interval=10,
            decode_responses=True,
            retry=Retry(ExponentialWithJitterBackoff(base=0.1, cap=1.0), retries=2),
            retry_on_error=[RedisConnectionError, RedisTimeoutError],
        )

    async def start(self) -> None:
        """Nothing to do: the client connects on first use."""

    async def stop(self) -> None:
        await self.client.aclose()

    async def check(self) -> bool:
        return bool(await self.client.ping())


async def next_offsets(
    client: aioredis.Redis,
    key: Callable[[str, int], str],
    topic: str,
    partitions: list[int],
) -> dict[int, int]:
    """The offset to read next on each partition of ``topic`` that has a saved position.

    ``key`` builds the offset key (``redis_keys.<Service>.offset``); the saved value is the
    last offset applied (design.md §2.2, ADR 0008).
    """
    if not partitions:
        return {}
    saved = await client.mget([key(topic, partition) for partition in partitions])
    return {
        partition: int(value) + 1
        for partition, value in zip(partitions, saved, strict=True)
        if value is not None
    }
