"""passplan-ui's Redis store (redis-keys.md §4): what the screens render from.

Hash fields hold one JSON value each, as passplan-executive's API returned them. Everything
here can be rebuilt from passplan-executive's API and the topics.
"""

from __future__ import annotations

import json
import random
from datetime import datetime
from typing import Any

from contracts import format_time, parse_time
from service_kit.redis_keys import Ui as Keys

FINISHED = ("complete", "rejected", "cancelled")
UPCOMING = ("scheduled", "rejected")
KEEP_FINISHED_S = 3600
"""A finished contact stays 1 h (real) in the cache; history reads the executive."""
ALERTS_KEPT = 200
FORECAST_TTL_S = 300
FORECAST_JITTER = 0.1
CONTACT_SKIP = ("tasks",)
"""Kept apart, one hash per task; a contact's activities (with their approvals) and refusals
stay on the contact: its panel offers their Start, Cancel, Approve and Deny."""


def _encode(values: dict[str, Any]) -> dict[str, str]:
    return {key: json.dumps(value) for key, value in values.items()}


def _decode(values: dict[str, str]) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in values.items()}


def _score(timestamp: str) -> float:
    return parse_time(timestamp).timestamp()


def _keep_progress(task: dict[str, Any], before: dict[str, Any] | None) -> None:
    """command-control's progress may reach the UI before passplan-executive has it: a task
    read again doesn't go back to an earlier step of the same execution."""
    if (
        before is None
        or task["state"] == "complete"
        or before.get("execution_id") != task.get("execution_id")
    ):
        return
    if (before.get("step") or 0) > (task.get("step") or 0):
        task["step"] = before["step"]
    if task.get("step_count") is None and before.get("step_count") is not None:
        task["step_count"] = before["step_count"]
    if task["state"] == "starting" and before.get("state") == "running":
        task["state"] = "running"


def _put_tasks(
    pipe: Any, contact_id: str, tasks: list[dict[str, Any]], old: dict[str, dict[str, Any]]
) -> None:
    """A contact's tasks and their open prompts; prompts no longer open are removed."""
    new_prompts = []
    for task in tasks:
        task_key = Keys.task(task["task_id"])
        pipe.delete(task_key)
        values = {"prompt": None, **task, "contact_id": contact_id}
        _keep_progress(values, old.get(task["task_id"]))
        pipe.hset(task_key, mapping=_encode(values))
        prompt = task.get("prompt")
        if prompt:
            new_prompts.append(prompt["prompt_id"])
            pipe.hset(
                Keys.prompt(prompt["prompt_id"]),
                mapping=_encode({**prompt, "task_id": task["task_id"], "contact_id": contact_id}),
            )
            pipe.sadd(Keys.PROMPTS_OPEN, prompt["prompt_id"])
    for before in old.values():
        prompt_id = (before.get("prompt") or {}).get("prompt_id")
        if prompt_id and prompt_id not in new_prompts:
            pipe.srem(Keys.PROMPTS_OPEN, prompt_id)
            pipe.delete(Keys.prompt(prompt_id))


class UiStore:
    """Reads and writes passplan-ui's keys."""

    def __init__(self, redis: Any) -> None:
        self.redis = redis

    # ------------------------------------------------------------------------ contacts

    async def put_contact(self, detail: dict[str, Any]) -> tuple[bool, bool]:
        """Store one contact execution as ``GET /v1/contacts/{id}`` returns it. Returns
        whether it was active before and is active now."""
        contact_id: str = detail["contact_id"]
        scid: str = detail["scid"]
        state: str = detail["state"]
        tasks: list[dict[str, Any]] = detail.get("tasks", [])
        was_active = contact_id in await self.redis.smembers(Keys.CONTACTS_ACTIVE)
        old_tasks: list[str] = await self.redis.zrange(Keys.contact_tasks(contact_id), 0, -1)
        old: dict[str, dict[str, Any]] = {}
        for task_id in old_tasks:
            old[task_id] = _decode(await self.redis.hgetall(Keys.task(task_id)))
        fields = {k: v for k, v in detail.items() if k not in CONTACT_SKIP}
        contact_key, tasks_key = Keys.contact(contact_id), Keys.contact_tasks(contact_id)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(contact_key, mapping=_encode(fields))
            pipe.delete(tasks_key)
            if tasks:
                pipe.zadd(tasks_key, {t["task_id"]: i for i, t in enumerate(tasks)})
            _put_tasks(pipe, contact_id, tasks, old)
            if state == "active":
                pipe.sadd(Keys.CONTACTS_ACTIVE, contact_id)
            else:
                pipe.srem(Keys.CONTACTS_ACTIVE, contact_id)
            upcoming = Keys.spacecraft_contacts(scid)
            if state in UPCOMING:
                pipe.zadd(upcoming, {contact_id: _score(detail["aos"])})
            else:
                pipe.zrem(upcoming, contact_id)
            pipe.sadd(Keys.SCIDS, scid)
            for key in (contact_key, tasks_key, *(Keys.task(t["task_id"]) for t in tasks)):
                if state in FINISHED:
                    pipe.expire(key, KEEP_FINISHED_S)
                else:
                    pipe.persist(key)
            await pipe.execute()
        return was_active, state == "active"

    async def _hashes(self, keys: list[str]) -> list[dict[str, Any]]:
        """Several hashes in one round trip; missing ones are left out."""
        if not keys:
            return []
        async with self.redis.pipeline(transaction=False) as pipe:
            for key in keys:
                pipe.hgetall(key)
            found = await pipe.execute()
        return [_decode(fields) for fields in found if fields]

    async def contact(self, contact_id: str) -> dict[str, Any] | None:
        """One contact with its ``tasks``, or ``None`` if not cached."""
        fields = await self.redis.hgetall(Keys.contact(contact_id))
        if not fields:
            return None
        contact = _decode(fields)
        task_ids = await self.redis.zrange(Keys.contact_tasks(contact_id), 0, -1)
        contact["tasks"] = await self._hashes([Keys.task(task_id) for task_id in task_ids])
        return contact

    async def active(self) -> list[dict[str, Any]]:
        """Every active contact, by AOS then SCID."""
        found = []
        for contact_id in await self.redis.smembers(Keys.CONTACTS_ACTIVE):
            contact = await self.contact(contact_id)
            if contact is not None:
                found.append(contact)
        found.sort(key=lambda c: (c["aos"], c["scid"], c["contact_id"]))
        return found

    async def active_ids(self) -> set[str]:
        found: set[str] = await self.redis.smembers(Keys.CONTACTS_ACTIVE)
        return found

    async def contact_of_task(self, task_id: str) -> str | None:
        raw = await self.redis.hget(Keys.task(task_id), "contact_id")
        return json.loads(raw) if raw else None

    async def contact_of_execution(self, scid: str, contact_execution_id: str) -> str | None:
        for contact in await self.active():
            if contact["scid"] == scid and contact["contact_execution_id"] == contact_execution_id:
                return str(contact["contact_id"])
        return None

    async def progress(
        self, scid: str, execution_id: str, step: int | None, step_count: int
    ) -> str | None:
        """command-control's progress of the current execution of a task in an active
        contact: step k of N. Returns the contact ID, or ``None`` if no task runs it."""
        for contact in await self.active():
            if contact["scid"] != scid:
                continue
            for task in contact["tasks"]:
                if task.get("execution_id") == execution_id and task["state"] != "complete":
                    values: dict[str, Any] = {"step_count": step_count}
                    if step is not None:
                        values["step"] = step
                    if task["state"] == "starting":
                        values["state"] = "running"
                    await self.redis.hset(Keys.task(task["task_id"]), mapping=_encode(values))
                    return str(contact["contact_id"])
        return None

    async def ground_signal(self, contact_id: str, field: str, time: datetime) -> bool:
        """Ground AOS or LOS of a cached contact; False if it isn't cached."""
        key = Keys.contact(contact_id)
        if not await self.redis.exists(key):
            return False
        await self.redis.hset(key, field, json.dumps(format_time(time)))
        return True

    # ------------------------------------------------------------------------ upcoming

    async def put_upcoming(self, scid: str, items: list[dict[str, Any]]) -> None:
        """Replace the spacecraft's upcoming contacts (scheduled and rejected) with
        ``items`` as ``GET /v1/contacts`` lists them.

        A rejected contact is kept while it is listed; one no longer listed expires 1 h later
        (redis-keys.md §4), like a finished one."""
        key = Keys.spacecraft_contacts(scid)
        listed = {item["contact_id"] for item in items if item["state"] in UPCOMING}
        dropped = [c for c in await self.redis.zrange(key, 0, -1) if c not in listed]
        rejected = []
        for contact_id in dropped:
            state = await self.redis.hget(Keys.contact(contact_id), "state")
            if state is not None and json.loads(state) == "rejected":
                rejected.append(contact_id)
        async with self.redis.pipeline(transaction=True) as pipe:
            for contact_id in rejected:
                pipe.expire(Keys.contact(contact_id), KEEP_FINISHED_S)
            pipe.delete(key)
            pipe.sadd(Keys.SCIDS, scid)
            upcoming = [item for item in items if item["state"] in UPCOMING]
            if upcoming:
                pipe.zadd(key, {item["contact_id"]: _score(item["aos"]) for item in upcoming})
            for item in upcoming:
                contact_key = Keys.contact(item["contact_id"])
                pipe.hset(contact_key, mapping=_encode(item))
                pipe.persist(contact_key)
            await pipe.execute()

    async def upcoming(
        self, scid: str | None, start: datetime | None, end: datetime | None
    ) -> list[dict[str, Any]]:
        """Upcoming contacts by AOS, of one spacecraft or all, with AOS in [start, end)."""
        scids = [scid] if scid else sorted(await self.scids())
        low = "-inf" if start is None else start.timestamp()
        high = "+inf" if end is None else f"({end.timestamp()}"
        ids: list[str] = []
        for one in scids:
            ids += await self.redis.zrangebyscore(Keys.spacecraft_contacts(one), low, high)
        found = []
        for contact in await self._hashes([Keys.contact(contact_id) for contact_id in ids]):
            aos = parse_time(contact["aos"])
            if (start is None or aos >= start) and (end is None or aos < end):
                found.append(contact)
        found.sort(key=lambda c: (c["aos"], c["scid"], c["contact_id"]))
        return found

    # ------------------------------------------------------------------------ spacecraft

    async def scids(self) -> set[str]:
        found: set[str] = await self.redis.smembers(Keys.SCIDS)
        return found

    async def put_status(self, view: dict[str, Any]) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(Keys.spacecraft_status(view["scid"]), mapping=_encode(view))
            pipe.sadd(Keys.SCIDS, view["scid"])
            await pipe.execute()

    async def status(self, scid: str) -> dict[str, Any] | None:
        fields = await self.redis.hgetall(Keys.spacecraft_status(scid))
        return _decode(fields) if fields else None

    async def put_statuses(self, views: list[dict[str, Any]]) -> list[str]:
        """Store spacecraft statuses as ``GET /v1/spacecraft`` lists them and return the
        SCIDs whose status changed. Only those are written: one pipeline reads the stored
        ones and one writes the changes, whatever the size of the fleet (#45)."""
        if not views:
            return []
        encoded = [(view["scid"], _encode(view)) for view in views]
        async with self.redis.pipeline(transaction=False) as pipe:
            for scid, _ in encoded:
                pipe.hgetall(Keys.spacecraft_status(scid))
            stored = await pipe.execute()
        changed = [
            (scid, fields)
            for (scid, fields), before in zip(encoded, stored, strict=True)
            if before != fields
        ]
        if changed:
            async with self.redis.pipeline(transaction=True) as pipe:
                for scid, fields in changed:
                    pipe.delete(Keys.spacecraft_status(scid))
                    pipe.hset(Keys.spacecraft_status(scid), mapping=fields)
                pipe.sadd(Keys.SCIDS, *(scid for scid, _ in changed))
                await pipe.execute()
        return [scid for scid, _ in changed]

    async def statuses(self) -> list[dict[str, Any]]:
        """Every known spacecraft's status in SCID order, ``{"scid": ...}`` where none is
        stored, in two round trips (#45)."""
        scids = sorted(await self.scids())
        if not scids:
            return []
        async with self.redis.pipeline(transaction=False) as pipe:
            for scid in scids:
                pipe.hgetall(Keys.spacecraft_status(scid))
            stored = await pipe.execute()
        return [
            _decode(fields) if fields else {"scid": scid}
            for scid, fields in zip(scids, stored, strict=True)
        ]

    async def put_list(self, scid: str, update: dict[str, Any]) -> bool:
        """Store a dynamic list unless an older version than the one stored: an edit's
        answer may reach the UI before the topic's update. Returns whether it was written."""
        before = await self.dynamic_list(scid)
        if before is not None and (before.get("list_version") or 0) > (
            update.get("list_version") or 0
        ):
            return False
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.set(Keys.spacecraft_dynamic_list(scid), json.dumps(update))
            pipe.sadd(Keys.SCIDS, scid)
            await pipe.execute()
        return True

    async def dynamic_list(self, scid: str) -> dict[str, Any] | None:
        raw = await self.redis.get(Keys.spacecraft_dynamic_list(scid))
        return json.loads(raw) if raw else None

    # ------------------------------------------------------------------------ alerts, prompts

    async def add_alert(self, alert: dict[str, Any]) -> None:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.lpush(Keys.ALERTS_RECENT, json.dumps(alert))
            pipe.ltrim(Keys.ALERTS_RECENT, 0, ALERTS_KEPT - 1)
            await pipe.execute()

    async def alerts(self, count: int = ALERTS_KEPT) -> list[dict[str, Any]]:
        raw = await self.redis.lrange(Keys.ALERTS_RECENT, 0, count - 1)
        return [json.loads(item) for item in raw]

    async def alert_count(self) -> int:
        count: int = await self.redis.llen(Keys.ALERTS_RECENT)
        return count

    async def prompt_count(self) -> int:
        count: int = await self.redis.scard(Keys.PROMPTS_OPEN)
        return count

    # ------------------------------------------------------------------------ forecasts

    async def forecast(self, scid: str) -> dict[str, Any] | None:
        raw = await self.redis.get(Keys.forecast_cache(scid))
        return json.loads(raw) if raw else None

    async def put_forecast(self, scid: str, update: dict[str, Any], *, only_cached: bool) -> bool:
        """Cache a forecast for 5 min plus jitter. With ``only_cached`` only one that is
        already cached is replaced: a forecast is loaded when a contact is opened, never
        before (TC-42). Returns whether it was written."""
        key = Keys.forecast_cache(scid)
        if only_cached and not await self.redis.exists(key):
            return False
        ttl = int(FORECAST_TTL_S * (1 + random.uniform(0, FORECAST_JITTER)))
        await self.redis.set(key, json.dumps(update), ex=ttl)
        return True

    # ------------------------------------------------------------------------ offsets

    async def save_offset(self, topic: str, partition: int, offset: int) -> None:
        await self.redis.set(Keys.offset(topic, partition), str(offset))
