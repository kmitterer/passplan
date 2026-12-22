"""Execution records in Redis (docs/redis-keys.md §6, ADR 0008).

``command-control:execution:{execution_id}`` is a hash with one JSON value per field: the
fields of ``GET /v1/executions/{id}`` plus ``traceparent``. It has no TTL while the
execution runs and 24 h (real) once it is complete. ``command-control:executions:active``
holds the IDs whose ``task.finish`` isn't published yet: a restart finishes those not complete
as ``interrupted by restart`` and publishes the others' recorded finish.
"""

from __future__ import annotations

import json
from typing import Any

import redis.asyncio as aioredis
from service_kit.redis_keys import CommandControl

KEEP_FINISHED_S = 24 * 3600
INTERNAL_FIELDS = ("traceparent",)


class ExecutionStore:
    def __init__(self, redis: aioredis.Redis) -> None:
        self._redis = redis

    async def save(self, execution_id: str, fields: dict[str, Any]) -> None:
        """Write the record; ``fields["state"] == "complete"`` starts its 24 h. The ID stays
        in the active set until :meth:`published`."""
        key = CommandControl.execution(execution_id)
        mapping: dict[Any, Any] = {name: json.dumps(value) for name, value in fields.items()}
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=mapping)
            if fields.get("state") == "complete":
                pipe.expire(key, KEEP_FINISHED_S)
            else:
                pipe.persist(key)
            pipe.sadd(CommandControl.EXECUTIONS_ACTIVE, execution_id)
            await pipe.execute()

    async def load(self, execution_id: str) -> dict[str, Any] | None:
        raw: dict[Any, Any] = await self._redis.hgetall(CommandControl.execution(execution_id))
        if not raw:
            return None
        return {name: json.loads(value) for name, value in raw.items()}

    async def exists(self, execution_id: str) -> bool:
        return await self.load(execution_id) is not None

    async def active(self) -> list[str]:
        members: set[Any] = await self._redis.smembers(CommandControl.EXECUTIONS_ACTIVE)
        return sorted(members)

    async def published(self, execution_id: str) -> None:
        """``task.finish`` is out: a restart has nothing left to do for it."""
        await self._redis.srem(CommandControl.EXECUTIONS_ACTIVE, execution_id)


def public(record: dict[str, Any]) -> dict[str, Any]:
    """The API view of a record: internal fields and fields without a value left out."""
    return {
        name: value
        for name, value in record.items()
        if name not in INTERNAL_FIELDS and value is not None
    }
