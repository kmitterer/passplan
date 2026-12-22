"""passplan-executive's Redis keys (redis-keys.md §3).

A cache in front of PostgreSQL, written after each commit, plus the spacecraft-state
consumer's latest values and saved offsets. A failed write is logged and never fails the
change: PostgreSQL stays the source of truth.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from contracts.fields import format_time
from redis.exceptions import RedisError
from service_kit import actions
from service_kit.redis_keys import Executive as Keys

from passplan_executive.domain import ContactExecution, Spacecraft, Task, Telemetry
from passplan_executive.engine import Effects

log = logging.getLogger(__name__)

COMPLETE_TTL_S = 3600
"""Keys of a completed contact expire 1 h (real) after it completes."""


def _t(value: Any) -> str:
    return format_time(value) if value is not None else ""


def _contact_hash(c: ContactExecution) -> dict[str, str]:
    return {
        "contact_execution_id": c.contact_execution_id,
        "scid": c.scid,
        "contact_id": c.contact_id,
        "contact_type": c.contact_type,
        "antenna": c.antenna,
        "aos": _t(c.aos),
        "los": _t(c.los),
        "start_at": _t(c.start_at),
        "stop_at": _t(c.stop_at),
        "state": c.state,
        "result": c.result or "",
        "reason": c.reason or "",
        "held": "true" if c.held else "false",
    }


def _task_hash(t: Task, c: ContactExecution) -> dict[str, str]:
    execution = c.executions.get(t.current_execution_id)
    return {
        "task_id": t.task_id,
        "contact_id": c.contact_id,
        "activity_id": t.activity_id,
        "kind": t.kind,
        "procedure_id": t.procedure_id,
        "state": t.state,
        "execution_id": t.current_execution_id,
        "step": str(execution.step if execution else 0),
        "step_count": str(execution.step_count or "") if execution else "",
        "result": t.result or "",
        "reason": t.reason or "",
    }


def _queue_contact(pipe: Any, c: ContactExecution) -> None:
    key, tasks_key = Keys.contact(c.contact_id), Keys.contact_tasks(c.contact_id)
    pipe.delete(key, tasks_key)
    pipe.hset(key, mapping=_contact_hash(c))
    for task in c.tasks:
        started = task.started_at.timestamp() if task.started_at else 0.0
        pipe.zadd(tasks_key, {task.task_id: started})
        pipe.hset(Keys.task(task.task_id), mapping=_task_hash(task, c))
    if c.phase == "active":
        pipe.sadd(Keys.CONTACTS_ACTIVE, c.contact_id)
    else:
        pipe.srem(Keys.CONTACTS_ACTIVE, c.contact_id)
    if c.phase in ("complete", "rejected", "cancelled"):
        for k in (key, tasks_key, *(Keys.task(t.task_id) for t in c.tasks)):
            pipe.expire(k, COMPLETE_TTL_S)


def _queue_list(pipe: Any, sc: Spacecraft) -> None:
    key = Keys.spacecraft_dynamic_list(sc.scid)
    pipe.delete(key)
    if sc.dynamic:
        pipe.zadd(key, {a.activity_id: i for i, a in enumerate(sc.dynamic)})


async def write(redis: Any, sc: Spacecraft, fx: Effects) -> None:
    """What one committed change touched."""
    try:
        async with redis.pipeline(transaction=True) as pipe:
            for contact_execution_id in sorted(fx.contacts):
                contact = sc.contacts.get(contact_execution_id)
                if contact is not None:
                    _queue_contact(pipe, contact)
            if fx.dynamic_list:
                _queue_list(pipe, sc)
            await pipe.execute()
    except (RedisError, OSError):
        _not_written(sc.scid)


async def write_all(redis: Any, sc: Spacecraft) -> None:
    """Everything of one spacecraft (startup: the cache may have been emptied)."""
    try:
        async with redis.pipeline(transaction=True) as pipe:
            for contact in sc.contacts.values():
                _queue_contact(pipe, contact)
            _queue_list(pipe, sc)
            await pipe.execute()
    except (RedisError, OSError):
        _not_written(sc.scid)


async def write_state(
    redis: Any, scid: str, telemetry: Telemetry, position: tuple[str, int, int]
) -> None:
    """The latest values of one spacecraft and the offset of the report applied."""
    topic, partition, offset = position
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.hset(
                Keys.spacecraft_state(scid),
                mapping={
                    "sampled_at": format_time(telemetry.sampled_at),
                    "values": json.dumps(telemetry.values),
                },
            )
            pipe.set(Keys.offset(topic, partition), str(offset))
            await pipe.execute()
    except (RedisError, OSError):
        _not_written(scid)


def _not_written(scid: str) -> None:
    log.warning(
        "Cache not written",
        extra={
            "event.action": actions.CACHE_NOT_WRITTEN,
            "event.outcome": "failure",
            "labels": {"scid": scid},
        },
    )
