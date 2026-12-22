"""The scenario runner's scripted faults (design.md §6.8, REQ-704).

Each entry ``{at, target, fault}`` is posted to the target emulator's ``POST /v1/faults`` once
simulated time reaches ``at``. The runner waits on the shared clock, so a speed change or a
pause moves the moment in real time, and an entry added at run time wakes it at once.

- Entries are numbered: the scenario's first (0, 1, ...), then those added with
  ``POST /v1/scenario/faults`` in the order they were added.
- Each entry is posted once. After a 2xx its index joins ``sim-clock:faults:posted`` (with
  its time in ``sim-clock:faults:posted-at``), so a restart doesn't post it again.
- A post that fails (no answer, 5xx, 408, 409, 429) is retried with backoff and full jitter
  until it succeeds. Any other 4xx (422: the emulator refused the body; 404: an unknown
  vehicle) is logged as an ``error`` once and not retried; the entry is ``rejected``.
- Posts to one target go one at a time, in order of ``at`` then index; targets don't wait for
  each other.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from contracts.fields import format_time, parse_time
from redis.asyncio import Redis
from service_kit import actions
from service_kit.backoff import backoff_delays, retry_with_backoff
from service_kit.problem import ProblemError
from service_kit.redis_keys import SimClock as Keys
from simclock import SimClock

from sim_clock.scenario import ScenarioFault

log = logging.getLogger(__name__)

TIMEOUT_S = 5.0
"""Each post times out after 5 s real (design.md §8)."""
RETRYABLE = frozenset({408, 409, 429})
"""4xx answers that may succeed later; every other 4xx is final."""

State = Literal["pending", "posted", "rejected"]
Source = Literal["scenario", "added"]


@dataclass(frozen=True)
class FaultEntry:
    index: int
    source: Source
    fault: ScenarioFault


@dataclass(frozen=True)
class SavedFaults:
    """What the store remembers: entries added at run time and what became of each entry."""

    added: list[ScenarioFault]
    posted: dict[int, datetime | None]
    rejected: set[int]


class FaultStore(Protocol):
    async def load(self) -> SavedFaults: ...

    async def add(self, fault: ScenarioFault) -> int:
        """Append an entry; returns its position among the added entries (0-based)."""
        ...

    async def mark_posted(self, index: int, posted_at: datetime) -> None: ...

    async def mark_rejected(self, index: int) -> None: ...


class FaultPoster(Protocol):
    async def post(self, target: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        """``(status, JSON body or None)``; raises ``OSError`` when the target doesn't answer."""
        ...


class FaultRunner:
    """Posts the scripted faults on time. A component: ready once its state is loaded."""

    name = "fault-runner"

    def __init__(
        self,
        clock: SimClock,
        scenario_faults: Callable[[], tuple[ScenarioFault, ...]],
        store: FaultStore,
        poster: FaultPoster,
        *,
        rng: random.Random | None = None,
    ) -> None:
        self._clock = clock
        self._scenario_faults = scenario_faults
        self._store = store
        self._poster = poster
        self._rng = rng or random.Random()
        self._entries: list[FaultEntry] = []
        self._posted: dict[int, datetime | None] = {}
        self._rejected: set[int] = set()
        self._started: set[int] = set()
        self._target_locks: dict[str, asyncio.Lock] = {}
        self._wake = asyncio.Event()
        self._add_lock = asyncio.Lock()
        self._loaded = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._deliveries: set[asyncio.Task[None]] = set()

    # ---------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="fault-runner")

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._deliveries) if t is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def check(self) -> bool:
        return self._loaded.is_set()

    async def _run(self) -> None:
        saved = await retry_with_backoff("redis", self._store.load)
        scenario = self._scenario_faults()
        self._entries = [FaultEntry(i, "scenario", f) for i, f in enumerate(scenario)]
        self._entries += [
            FaultEntry(len(scenario) + i, "added", f) for i, f in enumerate(saved.added)
        ]
        self._posted = dict(saved.posted)
        self._rejected = set(saved.rejected)
        self._loaded.set()
        await self._clock.wait_known()
        while True:
            self._wake.clear()
            now = self._clock.now()
            upcoming: datetime | None = None
            for entry in sorted(self._open(), key=lambda e: (e.fault.at, e.index)):
                if entry.fault.at <= now:
                    self._deliver_later(entry)
                elif upcoming is None:
                    upcoming = entry.fault.at
            # Simulated time: sleep_until re-arms on every anchor (speed change, pause).
            await self._clock.wait_event(self._wake, until=upcoming)

    def _open(self) -> Iterator[FaultEntry]:
        for entry in self._entries:
            i = entry.index
            if i not in self._posted and i not in self._rejected and i not in self._started:
                yield entry

    # ---------------------------------------------------------------- entries

    async def add(self, fault: ScenarioFault) -> FaultEntry:
        """Append an entry (kept in Redis, so it survives a restart) and wake the runner."""
        if not self._loaded.is_set():
            raise ProblemError(503, "faults-not-loaded", "The scenario runner isn't ready yet")
        async with self._add_lock:
            try:
                position = await self._store.add(fault)
            except Exception as exc:
                raise ProblemError(
                    503, "faults-not-saved", "Redis is unavailable; the fault wasn't added"
                ) from exc
            scenario_count = sum(1 for e in self._entries if e.source == "scenario")
            entry = FaultEntry(scenario_count + position, "added", fault)
            self._entries.append(entry)
            self._entries.sort(key=lambda e: e.index)
        self._wake.set()
        return entry

    def entries(self) -> list[tuple[FaultEntry, State, datetime | None]]:
        """Every entry with its state and, once posted, when (simulated)."""
        if not self._loaded.is_set():
            raise ProblemError(503, "faults-not-loaded", "The scenario runner isn't ready yet")
        return [(e, self._state(e.index), self._posted.get(e.index)) for e in self._entries]

    def _state(self, index: int) -> State:
        if index in self._posted:
            return "posted"
        if index in self._rejected:
            return "rejected"
        return "pending"

    # ---------------------------------------------------------------- posting

    def _deliver_later(self, entry: FaultEntry) -> None:
        self._started.add(entry.index)
        task = asyncio.create_task(self._deliver(entry), name=f"fault-{entry.index}")
        self._deliveries.add(task)
        task.add_done_callback(self._deliveries.discard)

    async def _deliver(self, entry: FaultEntry) -> None:
        fault = entry.fault
        lock = self._target_locks.setdefault(fault.target, asyncio.Lock())
        details: dict[str, Any] = {
            "index": entry.index,
            "target": fault.target,
            "kind": fault.kind,
            "at": format_time(fault.at),
        }
        try:
            async with lock:
                await self._post_until_done(entry, details)
        finally:
            self._started.discard(entry.index)

    async def _post_until_done(self, entry: FaultEntry, details: dict[str, Any]) -> None:
        fault = entry.fault
        delays = backoff_delays(rng=self._rng)
        attempt = 0
        while True:
            attempt += 1
            status: int | None = None
            body: Any = None
            error: str | None = None
            try:
                status, body = await self._poster.post(fault.target, fault.fault)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = type(exc).__name__
            if status is not None and 200 <= status < 300:
                await self._posted_now(entry, details, body)
                return
            if status is not None and 400 <= status < 500 and status not in RETRYABLE:
                await self._rejected_now(entry, details, status)
                return
            log.log(
                logging.WARNING if attempt == 1 else logging.DEBUG,
                "Scripted fault not posted, retrying",
                extra={
                    "event.action": actions.FAULT_NOT_POSTED,
                    "event.outcome": "failure",
                    "event.reason": "no-answer" if status is None else f"status-{status}",
                    "details": details | {"attempt": attempt, "error": error},
                },
            )
            await asyncio.sleep(next(delays))

    async def _posted_now(self, entry: FaultEntry, details: dict[str, Any], body: Any) -> None:
        posted_at = self._clock.now()
        self._posted[entry.index] = posted_at
        fault_id = body.get("fault_id") if isinstance(body, dict) else None
        log.info(
            "Scripted fault posted",
            extra={
                "event.action": actions.FAULT_POSTED,
                "event.outcome": "success",
                "details": details | {"fault_id": fault_id, "posted_at": format_time(posted_at)},
            },
        )
        await retry_with_backoff("redis", lambda: self._store.mark_posted(entry.index, posted_at))

    async def _rejected_now(self, entry: FaultEntry, details: dict[str, Any], status: int) -> None:
        self._rejected.add(entry.index)
        log.error(
            "Scripted fault refused by its target; not retried",
            extra={
                "event.action": actions.FAULT_REJECTED,
                "event.outcome": "failure",
                "event.reason": f"status-{status}",
                "details": details,
            },
        )
        await retry_with_backoff("redis", lambda: self._store.mark_rejected(entry.index))


# -------------------------------------------------------------------- adapters


class RedisFaultStore:
    """The runner's state in Redis (redis-keys.md §6)."""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def load(self) -> SavedFaults:
        added_raw = await self._client.lrange(Keys.FAULTS_ADDED, 0, -1)
        posted_raw = await self._client.smembers(Keys.FAULTS_POSTED)
        posted_at_raw = await self._client.hgetall(Keys.FAULTS_POSTED_AT)
        rejected_raw = await self._client.smembers(Keys.FAULTS_REJECTED)
        added = [ScenarioFault.model_validate(json.loads(item)) for item in added_raw]
        posted: dict[int, datetime | None] = {}
        for item in posted_raw:
            at = posted_at_raw.get(item)
            posted[int(item)] = parse_time(str(at)) if at else None
        return SavedFaults(added, posted, {int(i) for i in rejected_raw})

    async def add(self, fault: ScenarioFault) -> int:
        length = await self._client.rpush(Keys.FAULTS_ADDED, fault.model_dump_json())
        return int(length) - 1

    async def mark_posted(self, index: int, posted_at: datetime) -> None:
        async with self._client.pipeline(transaction=True) as pipe:
            pipe.sadd(Keys.FAULTS_POSTED, str(index))
            pipe.hset(Keys.FAULTS_POSTED_AT, str(index), format_time(posted_at))
            await pipe.execute()

    async def mark_rejected(self, index: int) -> None:
        await self._client.sadd(Keys.FAULTS_REJECTED, str(index))


class HttpFaultPoster:
    """Posts to ``<target URL>/v1/faults`` with plain ``urllib`` in a worker thread."""

    def __init__(self, urls: Mapping[str, str]) -> None:
        self._urls = {target: url.rstrip("/") for target, url in urls.items()}

    async def post(self, target: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        url = f"{self._urls[target]}/v1/faults"
        data = json.dumps(body).encode("utf-8")
        async with asyncio.timeout(TIMEOUT_S + 1):
            return await asyncio.to_thread(_post, url, data)


def _post(url: str, data: bytes) -> tuple[int, Any]:
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read())


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None
