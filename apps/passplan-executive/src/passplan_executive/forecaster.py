"""The Forecaster (design.md §4.1, REQ-055, REQ-056): computes each spacecraft's forecast in
the background after a change and publishes it on its own compacted topic,
``passplan.forecast.v1``, never on a topic of as-run results.

A change marks its spacecraft; the forecaster waits :data:`SETTLE_S` (real) so that a burst
of changes gives one forecast, computes the marked spacecraft, publishes each forecast and
caches it in Redis. A forecast is derived data: it goes straight to Kafka, not through the
outbox, and one that can't be published is tried again until a newer one replaces it. At
start-up every spacecraft's forecast is published once, so the topic matches the state.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
from collections.abc import Callable
from typing import Any, Protocol

from contracts import CloudEvent, ForecastUpdate, events
from redis.exceptions import RedisError
from service_kit import actions
from service_kit.redis_keys import Executive as Keys
from simclock import SimClock

from passplan_executive import forecast
from passplan_executive.domain import Catalog, Spacecraft

log = logging.getLogger(__name__)

SERVICE = "passplan-executive"
SETTLE_S = 0.1
"""Real seconds to wait after the first change, so a burst gives one forecast (well within
REQ-055's 5 s)."""
RETRY_S = 1.0
CACHE_TTL_S = 300
CACHE_JITTER = 0.1


class Publisher(Protocol):
    async def publish(self, topic: str, key: str, event: CloudEvent) -> None: ...


class Forecaster:
    """Recomputes and publishes forecasts of the spacecraft :meth:`mark` names."""

    name = "forecaster"

    def __init__(
        self,
        fleet: Callable[[], dict[str, Spacecraft]],
        catalog: Callable[[], Catalog],
        ready: asyncio.Event,
        producer: Publisher,
        clock: SimClock,
        *,
        redis: Any = None,
        settle_s: float = SETTLE_S,
    ) -> None:
        self._fleet = fleet
        self._catalog = catalog
        self._ready = ready
        self._producer = producer
        self._clock = clock
        self._redis = redis
        self._settle_s = settle_s
        self._dirty: set[str] = set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.latest: dict[str, ForecastUpdate] = {}
        """The latest forecast computed for each spacecraft."""

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="forecaster")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def check(self) -> bool:
        return True

    def mark(self, scid: str) -> None:
        """The spacecraft's schedule, a template, its list or a task result changed."""
        self._dirty.add(scid)
        self._wake.set()

    def current(self, scid: str) -> ForecastUpdate | None:
        """The latest forecast, computed now if there is none yet; ``None`` for an unknown
        spacecraft."""
        found = self.latest.get(scid)
        if found is not None:
            return found
        sc = self._fleet().get(scid)
        if sc is None:
            return None
        found = self.latest[scid] = forecast.compute(sc, self._catalog(), self._clock.now())
        return found

    async def _run(self) -> None:
        await self._ready.wait()
        for scid in self._fleet():
            self.mark(scid)
        while True:
            await self._wake.wait()
            await asyncio.sleep(self._settle_s)
            self._wake.clear()
            if not await self.publish_marked():
                await asyncio.sleep(RETRY_S)

    async def publish_marked(self) -> bool:
        """Compute and publish every marked spacecraft; False if one couldn't be published
        (it stays marked)."""
        dirty, self._dirty = self._dirty, set()
        ok = True
        for scid in sorted(dirty):
            sc = self._fleet().get(scid)
            if sc is None:
                continue
            update = forecast.compute(sc, self._catalog(), self._clock.now())
            self.latest[scid] = update
            if not await self._publish(update):
                self.mark(scid)
                ok = False
            await self._cache(update)
        return ok

    async def _publish(self, update: ForecastUpdate) -> bool:
        event = CloudEvent.build(
            type=events.FORECAST_UPDATE,
            source=SERVICE,
            time=update.computed_at,
            subject=update.scid,
            data=update,
        )
        try:
            await self._producer.publish(
                events.topic_for(events.FORECAST_UPDATE), update.scid, event
            )
        except Exception:
            log.warning(
                "Forecast not published; trying again",
                extra={
                    "event.action": actions.FORECAST_NOT_PUBLISHED,
                    "event.outcome": "failure",
                    "labels": {"scid": update.scid},
                },
            )
            return False
        log.debug(
            "Forecast published",
            extra={
                "event.action": actions.FORECAST_PUBLISHED,
                "labels": {"scid": update.scid},
                "details": {"contacts": len(update.contacts)},
            },
        )
        return True

    async def _cache(self, update: ForecastUpdate) -> None:
        if self._redis is None:
            return
        ttl = int(CACHE_TTL_S * (1 + random.uniform(0, CACHE_JITTER)))
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                key = Keys.forecast_cache(update.scid)
                pipe.set(key, json.dumps(update.to_wire()))
                pipe.expire(key, ttl)
                await pipe.execute()
        except (RedisError, OSError):
            log.warning(
                "Cache not written",
                extra={
                    "event.action": actions.CACHE_NOT_WRITTEN,
                    "event.outcome": "failure",
                    "labels": {"scid": update.scid},
                },
            )
