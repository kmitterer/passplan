"""passplan-executive's state in PostgreSQL (design.md §4.6).

:func:`load` reads everything at startup; :func:`save` writes what one change touched
(:class:`~passplan_executive.engine.Effects`) with its outbox rows, in the caller's
transaction.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from contracts import CloudEvent, events
from service_kit import tracing
from service_kit.outbox import stage_event
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from passplan_executive.domain import (
    Activity,
    ContactExecution,
    DynamicActivity,
    DynamicApproval,
    Execution,
    Spacecraft,
    Task,
    UploadedLoad,
)
from passplan_executive.engine import Effects

SERVICE = "passplan-executive"
JSONB = postgresql.JSONB
TS = sa.DateTime(timezone=True)
metadata = sa.MetaData()

contact_table = sa.Table(
    "contact_execution",
    metadata,
    sa.Column("contact_execution_id", sa.Text, primary_key=True),
    sa.Column("scid", sa.Text),
    sa.Column("contact_id", sa.Text),
    sa.Column("schedule_version", sa.Integer),
    sa.Column("contact_type", sa.Text),
    sa.Column("antenna", sa.Text),
    sa.Column("aos", TS),
    sa.Column("los", TS),
    sa.Column("start_at", TS),
    sa.Column("stop_at", TS),
    sa.Column("state", sa.Text),
    sa.Column("result", sa.Text),
    sa.Column("reason", sa.Text),
    sa.Column("held", sa.Boolean),
    sa.Column("cancelled_at", TS),
    sa.Column("template_version", sa.Integer),
    sa.Column("window_start", TS),
    sa.Column("window_end", TS),
    sa.Column("refusals", JSONB),
    sa.Column("dynamic_tried", JSONB),
    sa.Column("held_up_alerted", sa.Boolean),
    sa.Column("dynamic_approvals_requested", sa.Boolean),
    sa.Column("dynamic_approvals", JSONB),
)
activity_table = sa.Table(
    "activity",
    metadata,
    sa.Column("contact_execution_id", sa.Text, primary_key=True),
    sa.Column("activity_id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text),
    sa.Column("procedure_id", sa.Text),
    sa.Column("arguments", JSONB),
    sa.Column("position", sa.Integer),
    sa.Column("phase", sa.Text),
    sa.Column("earliest_start", TS),
    sa.Column("expected_duration_s", sa.Float),
    sa.Column("bound", TS),
    sa.Column("scope", sa.Text),
    sa.Column("constraints", JSONB),
    sa.Column("hazardous", sa.Boolean),
    sa.Column("invalid", sa.Boolean),
    sa.Column("state", sa.Text),
    sa.Column("result", sa.Text),
    sa.Column("reason", sa.Text),
    sa.Column("task_id", sa.Text),
    sa.Column("approval_id", sa.Text),
    sa.Column("approval", sa.Text),
)
task_table = sa.Table(
    "task",
    metadata,
    sa.Column("task_id", sa.Text, primary_key=True),
    sa.Column("contact_execution_id", sa.Text),
    sa.Column("activity_id", sa.Text),
    sa.Column("kind", sa.Text),
    sa.Column("scid", sa.Text),
    sa.Column("procedure_id", sa.Text),
    sa.Column("scope", sa.Text),
    sa.Column("bound", TS),
    sa.Column("state", sa.Text),
    sa.Column("current_execution_id", sa.Text),
    sa.Column("executions", JSONB),
    sa.Column("result", sa.Text),
    sa.Column("failed_step", sa.Integer),
    sa.Column("reason", sa.Text),
    sa.Column("cancel_reason", sa.Text),
    sa.Column("started_at", TS),
    sa.Column("finished_at", TS),
    sa.Column("watch_since", TS),
    sa.Column("prompt_id", sa.Text),
    sa.Column("prompt_text", sa.Text),
    sa.Column("prompt_failed_step", sa.Integer),
    sa.Column("trace_id", sa.Text),
)
execution_table = sa.Table(
    "task_execution",
    metadata,
    sa.Column("execution_id", sa.Text, primary_key=True),
    sa.Column("task_id", sa.Text),
    sa.Column("contact_execution_id", sa.Text),
    sa.Column("state", sa.Text),
    sa.Column("step", sa.Integer),
    sa.Column("step_count", sa.Integer),
    sa.Column("result", sa.Text),
    sa.Column("message", sa.Text),
    sa.Column("failed_step", sa.Integer),
    sa.Column("requested_at", TS),
    sa.Column("last_progress_at", TS),
    sa.Column("finished_at", TS),
)
spacecraft_table = sa.Table(
    "spacecraft",
    metadata,
    sa.Column("scid", sa.Text, primary_key=True),
    sa.Column("passplan_mode", sa.Text),
    sa.Column("dynamic_list_mode", sa.Text),
    sa.Column("paused", sa.Boolean),
    sa.Column("commanding", sa.Text),
    sa.Column("commanding_execution_id", sa.Text),
    sa.Column("schedule_version", sa.Integer),
    sa.Column("uploaded_load", JSONB),
)
list_table = sa.Table(
    "dynamic_list",
    metadata,
    sa.Column("scid", sa.Text, primary_key=True),
    sa.Column("version", sa.Integer),
    sa.Column("activities", JSONB),
    sa.Column("removed", JSONB),
)


# ---------------------------------------------------------------- rows


def _contact_row(c: ContactExecution) -> dict[str, Any]:
    return {
        "contact_execution_id": c.contact_execution_id,
        "scid": c.scid,
        "contact_id": c.contact_id,
        "schedule_version": c.schedule_version,
        "contact_type": c.contact_type,
        "antenna": c.antenna,
        "aos": c.aos,
        "los": c.los,
        "start_at": c.start_at,
        "stop_at": c.stop_at,
        "state": c.state,
        "result": c.result,
        "reason": c.reason,
        "held": c.held,
        "cancelled_at": c.cancelled_at,
        "template_version": c.template_version,
        "window_start": c.window_start,
        "window_end": c.window_end,
        "refusals": c.refusals,
        "dynamic_tried": c.dynamic_tried,
        "held_up_alerted": c.held_up_alerted,
        "dynamic_approvals_requested": c.dynamic_approvals_requested,
        "dynamic_approvals": [a.to_json() for a in c.dynamic_approvals],
    }


def _activity_row(contact_execution_id: str, a: Activity) -> dict[str, Any]:
    return {
        "contact_execution_id": contact_execution_id,
        "activity_id": a.activity_id,
        "kind": "template",
        "procedure_id": a.procedure_id,
        "arguments": a.arguments,
        "position": a.position,
        "phase": a.phase,
        "earliest_start": a.earliest_start,
        "expected_duration_s": a.expected_duration_s,
        "bound": a.bound,
        "scope": a.scope,
        "constraints": a.constraints,
        "hazardous": a.hazardous,
        "invalid": a.invalid,
        "state": a.state,
        "result": a.result,
        "reason": a.reason,
        "task_id": a.task_id,
        "approval_id": a.approval_id,
        "approval": a.approval,
    }


def _task_row(t: Task) -> dict[str, Any]:
    return {
        "task_id": t.task_id,
        "contact_execution_id": t.contact_execution_id,
        "activity_id": t.activity_id,
        "kind": t.kind,
        "scid": t.scid,
        "procedure_id": t.procedure_id,
        "scope": t.scope,
        "bound": t.bound,
        "state": t.state,
        "current_execution_id": t.current_execution_id,
        "executions": t.executions,
        "result": t.result,
        "failed_step": t.failed_step,
        "reason": t.reason,
        "cancel_reason": t.cancel_reason,
        "started_at": t.started_at,
        "finished_at": t.finished_at,
        "watch_since": t.watch_since,
        "prompt_id": t.prompt_id,
        "prompt_text": t.prompt_text,
        "prompt_failed_step": t.prompt_failed_step,
        "trace_id": t.trace_id,
    }


def _task_from_row(row: Mapping[Any, Any]) -> Task:
    return Task(
        task_id=row["task_id"],
        contact_execution_id=row["contact_execution_id"],
        activity_id=row["activity_id"],
        kind=row["kind"],
        scid=row["scid"],
        procedure_id=row["procedure_id"],
        scope=row["scope"],
        bound=row["bound"],
        state=row["state"],
        current_execution_id=row["current_execution_id"],
        executions=list(row["executions"]),
        result=row["result"],
        failed_step=row["failed_step"],
        reason=row["reason"],
        cancel_reason=row["cancel_reason"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        trace_id=row["trace_id"],
        watch_since=row["watch_since"],
        prompt_id=row["prompt_id"],
        prompt_text=row["prompt_text"],
        prompt_failed_step=row["prompt_failed_step"],
    )


def _execution_row(contact_execution_id: str, e: Execution) -> dict[str, Any]:
    return {
        "execution_id": e.execution_id,
        "task_id": e.task_id,
        "contact_execution_id": contact_execution_id,
        "state": e.state,
        "step": e.step,
        "step_count": e.step_count,
        "result": e.result,
        "message": e.message,
        "failed_step": e.failed_step,
        "requested_at": e.requested_at,
        "last_progress_at": e.last_progress_at,
        "finished_at": e.finished_at,
    }


def _spacecraft_row(sc: Spacecraft) -> dict[str, Any]:
    return {
        "scid": sc.scid,
        "passplan_mode": sc.passplan_mode,
        "dynamic_list_mode": sc.dynamic_list_mode,
        "paused": sc.paused,
        "commanding": sc.commanding,
        "commanding_execution_id": sc.commanding_execution_id,
        "schedule_version": sc.schedule_version,
        "uploaded_load": sc.uploaded_load.to_doc() if sc.uploaded_load is not None else None,
    }


def _list_row(sc: Spacecraft) -> dict[str, Any]:
    return {
        "scid": sc.scid,
        "version": sc.list_version,
        "activities": [a.to_doc() for a in sc.dynamic],
        "removed": sc.removed,
    }


async def _upsert(connection: AsyncConnection, table: sa.Table, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    statement = postgresql.insert(table)
    keys = {c.name for c in table.primary_key.columns}
    statement = statement.on_conflict_do_update(
        index_elements=sorted(keys),
        set_={c.name: statement.excluded[c.name] for c in table.columns if c.name not in keys},
    )
    await connection.execute(statement, rows)


# ---------------------------------------------------------------- save


async def save(
    connection: AsyncConnection, sc: Spacecraft, fx: Effects, now: datetime
) -> list[CloudEvent]:
    """Write what ``fx`` touched and stage its events in the outbox. Returns the events."""
    if fx.deleted:
        await connection.execute(
            sa.delete(contact_table).where(
                contact_table.c.contact_execution_id.in_(sorted(fx.deleted))
            )
        )
    contacts = [sc.contacts[i] for i in sorted(fx.contacts) if i in sc.contacts]
    await _upsert(connection, contact_table, [_contact_row(c) for c in contacts])
    if contacts:
        # Activities are rebuilt with their template: replace them.
        await connection.execute(
            sa.delete(activity_table).where(
                activity_table.c.contact_execution_id.in_(
                    [c.contact_execution_id for c in contacts]
                )
            )
        )
        await _upsert(
            connection,
            activity_table,
            [_activity_row(c.contact_execution_id, a) for c in contacts for a in c.activities],
        )
        await _upsert(connection, task_table, [_task_row(t) for c in contacts for t in c.tasks])
        await _upsert(
            connection,
            execution_table,
            [
                _execution_row(c.contact_execution_id, e)
                for c in contacts
                for e in c.executions.values()
            ],
        )
    if fx.spacecraft:
        await _upsert(connection, spacecraft_table, [_spacecraft_row(sc)])
    if fx.dynamic_list:
        await _upsert(connection, list_table, [_list_row(sc)])
    staged: list[CloudEvent] = []
    current = tracing.current_traceparent()
    for out in fx.events:
        event = CloudEvent.build(
            type=out.event_type,
            source=SERVICE,
            time=now,
            subject=sc.scid,
            data=out.payload,
            traceparent=out.traceparent or current,
        )
        await stage_event(connection, events.topic_for(out.event_type), sc.scid, event)
        staged.append(event)
    return staged


# ---------------------------------------------------------------- load


async def load(connection: AsyncConnection, *, scid: str | None = None) -> dict[str, Spacecraft]:
    """Every spacecraft (or one) with its contact executions, tasks and dynamic list."""
    fleet: dict[str, Spacecraft] = {}

    def select(table: sa.Table) -> sa.Select[Any]:
        statement = sa.select(table)
        if scid is None:
            return statement
        if "scid" in table.c:
            return statement.where(table.c.scid == scid)
        owned = sa.select(contact_table.c.contact_execution_id).where(contact_table.c.scid == scid)
        return statement.where(table.c.contact_execution_id.in_(owned))

    def of(scid: str) -> Spacecraft:
        return fleet.setdefault(scid, Spacecraft(scid))

    # Every read is ordered: what is loaded, and so what is evaluated first after a restart,
    # must not depend on how PostgreSQL happens to return rows (TC-51).
    spacecraft_rows = select(spacecraft_table).order_by(spacecraft_table.c.scid)
    for row in (await connection.execute(spacecraft_rows)).mappings():
        sc = of(row["scid"])
        sc.passplan_mode = row["passplan_mode"]
        sc.dynamic_list_mode = row["dynamic_list_mode"]
        sc.commanding = row["commanding"]
        sc.commanding_execution_id = row["commanding_execution_id"]
        sc.schedule_version = row["schedule_version"]
        uploaded = row["uploaded_load"]
        sc.uploaded_load = UploadedLoad.from_doc(uploaded) if uploaded is not None else None
    for row in (
        await connection.execute(select(list_table).order_by(list_table.c.scid))
    ).mappings():
        sc = of(row["scid"])
        sc.list_version = row["version"]
        sc.dynamic = [DynamicActivity.from_doc(d) for d in row["activities"]]
        sc.removed = list(row["removed"])
    contacts: dict[str, ContactExecution] = {}
    contact_rows = select(contact_table).order_by(
        contact_table.c.aos, contact_table.c.contact_id, contact_table.c.contact_execution_id
    )
    for row in (await connection.execute(contact_rows)).mappings():
        contact = ContactExecution(
            contact_execution_id=row["contact_execution_id"],
            scid=row["scid"],
            contact_id=row["contact_id"],
            schedule_version=row["schedule_version"],
            contact_type=row["contact_type"],
            antenna=row["antenna"],
            aos=row["aos"],
            los=row["los"],
            state=row["state"],
            result=row["result"],
            reason=row["reason"],
            held=row["held"],
            cancelled_at=row["cancelled_at"],
            template_version=row["template_version"],
            window_start=row["window_start"],
            window_end=row["window_end"],
            refusals=dict(row["refusals"]),
            dynamic_tried=list(row["dynamic_tried"]),
            held_up_alerted=bool(row["held_up_alerted"]),
            dynamic_approvals_requested=bool(row["dynamic_approvals_requested"]),
            dynamic_approvals=[
                DynamicApproval.from_json(a) for a in row["dynamic_approvals"] or []
            ],
        )
        contacts[contact.contact_execution_id] = contact
        of(contact.scid).contacts[contact.contact_execution_id] = contact
    activities = select(activity_table).order_by(
        activity_table.c.contact_execution_id, activity_table.c.position
    )
    for row in (await connection.execute(activities)).mappings():
        contacts[row["contact_execution_id"]].activities.append(
            Activity(
                activity_id=row["activity_id"],
                procedure_id=row["procedure_id"],
                arguments=dict(row["arguments"]),
                position=row["position"],
                phase=row["phase"],
                earliest_start=row["earliest_start"],
                expected_duration_s=row["expected_duration_s"],
                bound=row["bound"],
                scope=row["scope"],
                constraints=list(row["constraints"]),
                hazardous=row["hazardous"],
                invalid=row["invalid"],
                state=row["state"],
                result=row["result"],
                reason=row["reason"],
                task_id=row["task_id"],
                approval_id=row["approval_id"],
                approval=row["approval"],
            )
        )
    tasks = select(task_table).order_by(task_table.c.started_at, task_table.c.task_id)
    for row in (await connection.execute(tasks)).mappings():
        contacts[row["contact_execution_id"]].tasks.append(_task_from_row(row))
    execution_rows = select(execution_table).order_by(execution_table.c.execution_id)
    for row in (await connection.execute(execution_rows)).mappings():
        contacts[row["contact_execution_id"]].executions[row["execution_id"]] = Execution(
            execution_id=row["execution_id"],
            task_id=row["task_id"],
            state=row["state"],
            step=row["step"],
            step_count=row["step_count"],
            result=row["result"],
            message=row["message"],
            failed_step=row["failed_step"],
            requested_at=row["requested_at"],
            last_progress_at=row["last_progress_at"],
            finished_at=row["finished_at"],
        )
    return fleet
