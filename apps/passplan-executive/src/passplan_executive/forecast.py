"""The forecast of one spacecraft (REQ-055, REQ-056, design.md §4.1 Forecaster).

Pure: ``now`` (simulated) is passed in. For every scheduled contact execution, and for what
is left of an active one, in AOS order, it projects the activities as the contact rules
would run them (design.md §4.3), one at a time:

- AOS-phase template activities in template order, each at its due time or when the one
  before ends; then the dynamic activities projected into the dynamic window; then the
  LOS-phase template activities, not before the window ends;
- a template activity that can't run gets ``reason`` instead of times: its procedure is
  missing, it is hazardous and not granted, or it doesn't fit before its
  bound (REQ-022's margin included);
- dynamic activities are taken from the list in order, each projected into the first
  window where it fits (and assumed to pass, so it isn't projected again); those that fit
  nowhere are left out. Those whose procedure is missing are left out: they wouldn't
  start; a hazardous one only goes into a contact whose approval for it is granted
  (per contact, BD-101). In manual DynamicListMode none are projected;
- telemetry constraints can't be predicted and are assumed to hold.

A running task is shown with its actual start and a projected end. Activities that are
complete are left out: their results are as-run, never part of a forecast (REQ-056).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from contracts import ForecastActivity, ForecastContact, ForecastUpdate

from passplan_executive.domain import (
    APPROVAL_MISSING,
    Activity,
    Catalog,
    ContactExecution,
    DynamicActivity,
    Spacecraft,
    time_fit,
)
from passplan_executive.engine import due_at, dynamic_approval_of

MAX_CONTACTS = 100
"""The forecast carries at most this many contacts per spacecraft, the earliest; it is
marked ``truncated`` when there were more (a Kafka message stays well under 1 MB)."""
WONT_FIT = "won't fit before its bound"


def compute(sc: Spacecraft, catalog: Catalog, now: datetime) -> ForecastUpdate:
    """The spacecraft's forecast at ``now``."""
    upcoming = sorted(
        (c for c in sc.contacts.values() if c.phase in ("scheduled", "active")),
        key=lambda c: (c.aos, c.contact_id),
    )
    truncated = len(upcoming) > MAX_CONTACTS
    candidates = [
        a
        for a in sc.dynamic
        if a.state == "listed"
        and not a.expired(now)  # an expired load is never started (REQ-027)
        and catalog.procedure(a.procedure_id) is not None
    ]
    if sc.dynamic_list_mode != "automated":
        candidates = []
    return ForecastUpdate(
        scid=sc.scid,
        computed_at=now,
        schedule_version=sc.schedule_version,
        list_version=sc.list_version,
        contacts=[
            _contact(contact, catalog, now, candidates) for contact in upcoming[:MAX_CONTACTS]
        ],
        truncated=truncated,
    )


def _contact(
    contact: ContactExecution,
    catalog: Catalog,
    now: datetime,
    candidates: list[DynamicActivity],
) -> ForecastContact:
    out: list[ForecastActivity] = []
    cursor = max(now, contact.start_at)
    task = contact.open_task()
    if task is not None:
        procedure = catalog.procedures.get(task.procedure_id)
        duration = procedure.expected_duration_s if procedure else 0.0
        started = task.started_at or now
        end = max(started + timedelta(seconds=duration), now)
        out.append(
            ForecastActivity(
                activity_id=task.activity_id,
                kind=task.kind,
                procedure_id=task.procedure_id,
                projected_start=started,
                projected_end=end,
                running=True,
                scope=procedure.scope if procedure else None,
                hazardous=bool(procedure and procedure.hazardous),
            )
        )
        cursor = max(cursor, end)
    planned = [a for a in contact.activities if a.state == "planned"]
    for activity in (a for a in planned if a.phase == "aos"):
        cursor = _template(contact, activity, catalog, cursor, out)
    if contact.window_start is not None and contact.window_end is not None:
        window_cursor = max(cursor, contact.window_start)
        for listed in list(candidates):
            if listed.activity_id in contact.dynamic_tried:
                continue
            procedure = catalog.procedure(listed.procedure_id)
            if procedure is None:  # pragma: no cover - filtered out before
                continue
            if procedure.hazardous and dynamic_approval_of(contact, listed.activity_id) != (
                "granted"
            ):
                continue  # not approved for this contact (BD-101)
            duration = procedure.expected_duration_s
            if not time_fit(window_cursor, duration, contact.window_end):
                continue
            end = window_cursor + timedelta(seconds=duration)
            out.append(
                ForecastActivity(
                    activity_id=listed.activity_id,
                    kind="dynamic",
                    procedure_id=listed.procedure_id,
                    projected_start=window_cursor,
                    projected_end=end,
                    scope=procedure.scope,
                    hazardous=procedure.hazardous,
                    approval="granted" if procedure.hazardous else None,
                )
            )
            candidates.remove(listed)
            window_cursor = end
        cursor = max(cursor, window_cursor)
    for activity in (a for a in planned if a.phase == "los"):
        cursor = _template(contact, activity, catalog, cursor, out)
    return ForecastContact(
        contact_id=contact.contact_id,
        contact_execution_id=contact.contact_execution_id,
        state="active" if contact.phase == "active" else "scheduled",
        aos=contact.aos,
        los=contact.los,
        dynamic_window_start=contact.window_start,
        dynamic_window_end=contact.window_end,
        activities=out,
    )


def _template(
    contact: ContactExecution,
    activity: Activity,
    catalog: Catalog,
    cursor: datetime,
    out: list[ForecastActivity],
) -> datetime:
    """Project one planned template activity; the time the next can start."""
    base: dict[str, Any] = {
        "activity_id": activity.activity_id,
        "kind": "template",
        "procedure_id": activity.procedure_id,
        "hazardous": activity.hazardous,
    }
    if activity.invalid or catalog.procedure(activity.procedure_id) is None:
        reason = f"procedure {activity.procedure_id} doesn't exist"
        out.append(ForecastActivity(**base, reason=reason))
        return cursor
    base["scope"] = activity.scope
    if activity.hazardous:
        if activity.approval != "granted":
            out.append(ForecastActivity(**base, reason=APPROVAL_MISSING, approval="required"))
            return cursor
        base["approval"] = "granted"
    start = max(cursor, due_at(contact, activity))
    if not time_fit(start, activity.expected_duration_s, activity.bound):
        out.append(ForecastActivity(**base, reason=WONT_FIT))
        return cursor
    end = start + timedelta(seconds=activity.expected_duration_s)
    out.append(ForecastActivity(**base, projected_start=start, projected_end=end))
    return end
