"""Startup reconciliation with command-control (design.md §4.6, REQ-062).

After a restart, every execution passplan-executive still thinks is running is looked up
with ``GET /v1/executions/{id}``: one that finished is applied as its ``task.finish``, one
that runs moves its task on. The task events themselves still arrive from Kafka; applying
them again changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Any

from contracts import TaskAdvance, TaskBegin, TaskFinish
from service_kit import actions

from passplan_executive import engine
from passplan_executive.domain import Spacecraft
from passplan_executive.engine import Ctx

log = logging.getLogger(__name__)

TIMEOUT_S = 2.0
MESSAGE_MAX = 500

Lookup = Callable[[str], Awaitable[dict[str, Any] | None]]
"""An execution as ``GET /v1/executions/{id}`` returns it, or ``None`` if unknown."""


class CommandControlError(Exception):
    """command-control didn't answer."""


def http_lookup(base_url: str) -> Lookup:
    """Look executions up on command-control at ``base_url``."""
    base = base_url.rstrip("/")

    def get(execution_id: str) -> dict[str, Any] | None:
        url = f"{base}/v1/executions/{urllib.parse.quote(execution_id, safe='')}"
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                body: dict[str, Any] = json.loads(response.read())
                return body
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise CommandControlError(str(exc.code)) from exc

    async def lookup(execution_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(get, execution_id)

    return lookup


def _unfinished(sc: Spacecraft) -> list[str]:
    ids: list[str] = []
    for contact in sc.contacts.values():
        for task in contact.tasks:
            execution = contact.executions.get(task.current_execution_id)
            if not task.complete and execution is not None and not execution.finished:
                ids.append(execution.execution_id)
    if sc.commanding_execution_id and sc.commanding_execution_id not in ids:
        ids.append(sc.commanding_execution_id)
    return ids


async def fetch(sc: Spacecraft, lookup: Lookup) -> dict[str, dict[str, Any]]:
    """command-control's view of each execution of ``sc`` that hasn't finished here."""
    views: dict[str, dict[str, Any]] = {}
    for execution_id in _unfinished(sc):
        try:
            view = await lookup(execution_id)
        except (OSError, CommandControlError, ValueError) as exc:
            log.warning(
                "Execution not reconciled: command-control didn't answer",
                extra={
                    "event.action": actions.EXECUTION_RECONCILED,
                    "event.outcome": "failure",
                    "event.reason": "no-answer",
                    "details": {"error": type(exc).__name__},
                    "labels": {"scid": sc.scid, "execution_id": execution_id},
                },
            )
            continue
        if view is None:
            log.warning(
                "Execution unknown to command-control; its bound applies",
                extra={
                    "event.action": actions.EXECUTION_RECONCILED,
                    "event.outcome": "unknown",
                    "labels": {"scid": sc.scid, "execution_id": execution_id},
                },
            )
            continue
        views[execution_id] = view
    return views


def apply(ctx: Ctx, views: dict[str, dict[str, Any]]) -> None:
    """Apply command-control's views as the task events that were missed."""
    sc = ctx.sc
    for execution_id, view in views.items():
        task_id = str(view.get("task_id", ""))
        base = {"scid": sc.scid, "task_id": task_id, "execution_id": execution_id}
        state = view.get("state")
        step = int(view.get("step") or 0)
        step_count = max(int(view.get("step_count") or 1), 1)
        if state == "complete" and view.get("result") in ("pass", "fail", "cancelled"):
            result = view["result"]
            failed = view.get("failed_step") if result == "fail" else None
            finish = TaskFinish(
                **base,
                result=result,
                step=step,
                failed_step=failed,
                message=str(view.get("message") or f"{result} (reconciled)")[:MESSAGE_MAX],
            )
            engine.on_finish(ctx, finish)
        elif state in ("running", "prompting"):
            found = engine.locate(sc, execution_id)
            if found is not None and found[1].state.startswith("starting"):
                engine.on_begin(ctx, TaskBegin(**base, step_count=step_count))
            if step >= 1:
                engine.on_advance(ctx, TaskAdvance(**base, step=step, step_count=step_count))
        log.info(
            "Execution reconciled",
            extra={
                "event.action": actions.EXECUTION_RECONCILED,
                "event.outcome": "success",
                "labels": {"scid": sc.scid, "task_id": task_id, "execution_id": execution_id},
                "details": {"state": state, "result": view.get("result")},
            },
        )
