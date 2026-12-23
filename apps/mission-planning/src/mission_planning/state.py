"""Mission Planning's restart state in Redis (docs/redis-keys.md §6, ADR 0008).

Per spacecraft: the latest schedule it published with its version, the activity IDs it
issued (BD-83) and what became of them; per partition of each topic it consumes
(``passplan.activity.v1``, ``passplan-administrator.activity.v1``,
``passplan.contact-request.v1``): the last offset applied, written in the same transaction
as the outcome it recorded.
"""

from __future__ import annotations

import json
from typing import Any

import redis.asyncio as aioredis
from contracts import ContactScheduleUpdate
from service_kit.redis_keys import MissionPlanning


class PlanningState:
    """Reads and writes Mission Planning's keys."""

    def __init__(self, redis: aioredis.Redis) -> None:
        self._redis = redis

    async def schedule_version(self, scid: str) -> int:
        """The version of the last schedule published for ``scid``; 0 if none."""
        raw = await self._redis.get(MissionPlanning.spacecraft_schedule(scid))
        if raw is None:
            return 0
        return int(json.loads(raw)["schedule_version"])

    async def record_schedule(self, update: ContactScheduleUpdate) -> None:
        await self._redis.set(
            MissionPlanning.spacecraft_schedule(update.scid), json.dumps(update.to_wire())
        )

    async def issued(self, scid: str, activity_id: str) -> bool:
        member = self._redis.sismember(MissionPlanning.spacecraft_activities(scid), activity_id)
        return bool(await member)

    async def record_issued(self, scid: str, activity_id: str) -> None:
        added = self._redis.sadd(MissionPlanning.spacecraft_activities(scid), activity_id)
        await added

    async def next_offsets(self, topic: str, partitions: list[int]) -> dict[int, int]:
        """The offset to read next on each partition that has a saved position."""
        positions: dict[int, int] = {}
        for partition in partitions:
            raw = await self._redis.get(MissionPlanning.offset(topic, partition))
            if raw is not None:
                positions[partition] = int(raw) + 1
        return positions

    async def record_offset(
        self,
        topic: str,
        partition: int,
        offset: int,
        *,
        outcome: tuple[str, str, dict[str, Any]] | None = None,
    ) -> None:
        """Save the offset applied and, in the same transaction, an outcome
        ``(scid, activity_id, record)``."""
        async with self._redis.pipeline(transaction=True) as pipe:
            if outcome is not None:
                scid, activity_id, record = outcome
                pipe.hset(
                    MissionPlanning.spacecraft_outcomes(scid), activity_id, json.dumps(record)
                )
            pipe.set(MissionPlanning.offset(topic, partition), str(offset))
            await pipe.execute()
