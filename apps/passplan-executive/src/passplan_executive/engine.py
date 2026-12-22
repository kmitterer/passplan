"""The rules that run one spacecraft's contacts (design.md §4.2 to §4.4).

Pure functions on a :class:`~passplan_executive.domain.Spacecraft`: ``now`` (simulated) is
passed in, and every change is noted in an :class:`Effects`: the events to publish and what
to save. The caller saves both in one transaction (outbox, REQ-061).

- :func:`apply_schedule`: ContactBuilder (REQ-001 to REQ-009).
- :func:`apply_dynamic_list`, :func:`apply_catalog`: lists and catalog changes.
- :func:`on_begin`, :func:`on_advance`, :func:`on_prompt`, :func:`on_finish`: command-control's
  task events for the current execution of a task (BD-56).
- :func:`evaluate`: everything due at ``now``: contact start and stop, the three phases, one
  task at a time, bounds, grading; :func:`next_due` says when to evaluate again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from contracts import (
    ActivityComplete,
    ActivityGrade,
    AlertRaise,
    ContactComplete,
    ContactReject,
    ContactScheduleUpdate,
    ContactStart,
    ContactStop,
    DynamicListUpdate,
    Payload,
    ScheduledContact,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskComplete,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    events,
)
from service_kit import actions

from passplan_executive import machines as m
from passplan_executive.domain import (
    APPROVAL_MISSING,
    BOUND_REACHED,
    CONTACT_STOPPED,
    NO_LONGER_FITS,
    Activity,
    Catalog,
    ContactExecution,
    DynamicActivity,
    Execution,
    Spacecraft,
    Task,
    absolute,
    build_activities,
    check_constraints,
    grade,
    in_scope,
    time_fit,
)

log = logging.getLogger(__name__)

NewId = Callable[[], str]
MAX_STEPS_PER_EVALUATION = 100
"""A guard against a rule that keeps firing: far more than one contact ever needs."""


@dataclass
class Outgoing:
    event_type: str
    payload: Payload


@dataclass
class Effects:
    """What a change did: events to publish and records to save, in one transaction."""

    events: list[Outgoing] = field(default_factory=list)
    contacts: set[str] = field(default_factory=set)
    """Contact executions to save (with their activities, tasks and executions)."""
    deleted: set[str] = field(default_factory=set)
    """Contact executions replaced by a new one for the same contact."""
    spacecraft: bool = False
    dynamic_list: bool = False

    def emit(self, event_type: str, payload: Payload) -> None:
        self.events.append(Outgoing(event_type, payload))

    @property
    def empty(self) -> bool:
        return not (
            self.events or self.contacts or self.deleted or self.spacecraft or self.dynamic_list
        )


class _Wait:
    """A start that must wait: another execution commands the spacecraft (REQ-028)."""


WAIT = _Wait()


def _labels(contact: ContactExecution, **more: str | None) -> dict[str, str]:
    labels = {
        "scid": contact.scid,
        "contact_id": contact.contact_id,
        "contact_execution_id": contact.contact_execution_id,
    }
    labels.update({k: v for k, v in more.items() if v is not None})
    return labels


def _info(message: str, action: str, labels: dict[str, str], **details: Any) -> None:
    extra: dict[str, Any] = {"event.action": action, "labels": labels}
    if details:
        extra["details"] = details
    log.info(message, extra=extra)


def _warn(message: str, action: str, labels: dict[str, str], reason: str | None = None) -> None:
    extra: dict[str, Any] = {"event.action": action, "labels": labels}
    if reason is not None:
        extra["event.reason"] = reason
    log.warning(message, extra=extra)


def _alert(
    sc: Spacecraft,
    fx: Effects,
    new_id: NewId,
    code: str,
    message: str,
    refs: dict[str, str],
) -> None:
    alert = AlertRaise(
        scid=sc.scid,
        alert_id=new_id(),
        code=code,  # type: ignore[arg-type]
        severity="warning",
        message=message[:500],
        refs=refs,
    )
    fx.emit(events.ALERT_RAISE, alert)
    _warn(message, actions.ALERT_RAISED, {"scid": sc.scid} | refs, code)


# ================================================================ ContactBuilder


def apply_schedule(
    sc: Spacecraft,
    update: ContactScheduleUpdate,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> None:
    """Compare a schedule snapshot with the spacecraft's contact executions (BD-08):
    create new ones, update scheduled ones in place, cancel those left out; active ones
    finish as they started (REQ-003). Then reject overlaps (BD-09) and contact types without
    a template (REQ-004)."""
    sc.schedule_version = update.schedule_version
    fx.spacecraft = True
    incoming = {c.contact_id for c in update.contacts}
    for contact in list(sc.contacts.values()):
        if contact.phase == "scheduled" and contact.contact_id not in incoming:
            contact.state = m.CONTACT.fire(contact.state, "ContactCancel")[1]
            fx.contacts.add(contact.contact_execution_id)
            _info("Contact cancelled by the schedule", actions.CONTACT_CANCELLED, _labels(contact))
    built = 0
    for item in sorted(update.contacts, key=lambda c: (c.aos, c.contact_id)):
        existing = sc.by_contact_id(item.contact_id)
        if existing is None:
            _new_contact(sc, item, update.schedule_version, catalog, now, fx, new_id)
            built += 1
        elif existing.phase == "scheduled":
            existing.schedule_version = update.schedule_version
            fx.contacts.add(existing.contact_execution_id)
            if _changed(existing, item):
                existing.aos, existing.los = item.aos, item.los
                existing.antenna, existing.contact_type = item.antenna, item.contact_type
                _build(sc, existing, catalog, fx, new_id)
        elif existing.phase in ("rejected", "cancelled") and (
            existing.phase == "cancelled" or _changed(existing, item)
        ):
            # A new contact under the same ID: its own contact execution.
            del sc.contacts[existing.contact_execution_id]
            fx.deleted.add(existing.contact_execution_id)
            fx.contacts.discard(existing.contact_execution_id)
            _new_contact(sc, item, update.schedule_version, catalog, now, fx, new_id)
            built += 1
    reject_overlaps(sc, fx, new_id)
    log.info(
        "Schedule applied",
        extra={
            "event.action": actions.CONTACTS_BUILT,
            "labels": {"scid": sc.scid},
            "details": {
                "schedule_version": update.schedule_version,
                "contacts": len(update.contacts),
                "built": built,
            },
        },
    )


def _changed(contact: ContactExecution, item: ScheduledContact) -> bool:
    return (contact.aos, contact.los, contact.antenna, contact.contact_type) != (
        item.aos,
        item.los,
        item.antenna,
        item.contact_type,
    )


def _new_contact(
    sc: Spacecraft,
    item: ScheduledContact,
    schedule_version: int,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> ContactExecution:
    contact = ContactExecution(
        contact_execution_id=new_id(),
        scid=sc.scid,
        contact_id=item.contact_id,
        schedule_version=schedule_version,
        contact_type=item.contact_type,
        antenna=item.antenna,
        aos=item.aos,
        los=item.los,
    )
    sc.contacts[contact.contact_execution_id] = contact
    fx.contacts.add(contact.contact_execution_id)
    _build(sc, contact, catalog, fx, new_id)
    return contact


def _build(
    sc: Spacecraft, contact: ContactExecution, catalog: Catalog, fx: Effects, new_id: NewId
) -> None:
    """(Re)build a scheduled contact's activities from its template (REQ-001, REQ-002)."""
    fx.contacts.add(contact.contact_execution_id)
    template = catalog.template(contact.contact_type)
    if template is None:
        contact.activities = []
        contact.template_version = None
        contact.window_start = contact.window_end = None
        _reject(sc, contact, fx, new_id, "template-missing")
        return
    contact.template_version = template.version
    window = template.document.dynamic_window
    contact.window_start = absolute(window.start, contact.aos, contact.los)
    contact.window_end = absolute(window.end, contact.aos, contact.los)
    contact.activities = build_activities(template, catalog, contact.aos, contact.los)
    for activity in contact.activities:
        if activity.invalid:
            _alert(
                sc,
                fx,
                new_id,
                "activity-invalid",
                f"Activity {activity.activity_id} of contact {contact.contact_id}: procedure "
                f"{activity.procedure_id} doesn't exist or was retired",
                {
                    "contact_id": contact.contact_id,
                    "activity_id": activity.activity_id,
                    "procedure_id": activity.procedure_id,
                },
            )


def _reject(
    sc: Spacecraft,
    contact: ContactExecution,
    fx: Effects,
    new_id: NewId,
    reason: str,
    overlapped: ContactExecution | None = None,
) -> None:
    contact.state = m.CONTACT.fire(contact.state, "ContactReject")[1]
    contact.reason = (
        f"overlaps contact {overlapped.contact_id}"
        if overlapped is not None
        else f"no template for contact type {contact.contact_type}"
    )
    fx.contacts.add(contact.contact_execution_id)
    fx.emit(
        events.CONTACT_REJECT,
        ContactReject(
            scid=sc.scid,
            contact_execution_id=contact.contact_execution_id,
            contact_id=contact.contact_id,
            reason=reason,  # type: ignore[arg-type]
            overlapped_contact_id=overlapped.contact_id if overlapped else None,
        ),
    )
    refs = {"contact_id": contact.contact_id}
    if overlapped is not None:
        refs["overlapped_contact_id"] = overlapped.contact_id
    code = "contact-rejected" if overlapped is not None else "template-missing"
    _alert(sc, fx, new_id, code, f"Contact {contact.contact_id} rejected: {contact.reason}", refs)


def reject_overlaps(sc: Spacecraft, fx: Effects, new_id: NewId) -> None:
    """BD-09: a scheduled contact whose AOS is before the LOS of the previous contact of its
    spacecraft is rejected (LOS1 <= AOS2 is accepted). Contacts already active or complete
    are never rejected, but count as previous contacts."""
    kept = [c for c in sc.contacts.values() if c.phase in ("scheduled", "active", "complete")]
    previous: ContactExecution | None = None
    for contact in sorted(kept, key=lambda c: (c.aos, c.contact_id)):
        if previous is not None and contact.aos < previous.los and contact.phase == "scheduled":
            _reject(sc, contact, fx, new_id, "overlap", overlapped=previous)
            continue
        if previous is None or contact.los > previous.los:
            previous = contact


# ================================================================ catalog and lists


def apply_catalog(
    sc: Spacecraft,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
    *,
    contact_type: str | None = None,
    procedure_id: str | None = None,
) -> None:
    """A template or procedure changed: rebuild the scheduled contact executions that use it
    (REQ-007). Active ones are unchanged. A contact rejected for want of a template gets a
    new contact execution once one exists. Listed dynamic activities are checked again."""
    for contact in list(sc.contacts.values()):
        uses = (contact_type is not None and contact.contact_type == contact_type) or (
            procedure_id is not None
            and any(a.procedure_id == procedure_id for a in contact.activities)
        )
        if not uses:
            continue
        if contact.phase == "scheduled":
            _build(sc, contact, catalog, fx, new_id)
        elif (
            contact.phase == "rejected"
            and contact.template_version is None
            and contact.start_at > now
            and catalog.template(contact.contact_type) is not None
        ):
            item = ScheduledContact(
                contact_id=contact.contact_id,
                antenna=contact.antenna,
                aos=contact.aos,
                los=contact.los,
                contact_type=contact.contact_type,
            )
            del sc.contacts[contact.contact_execution_id]
            fx.deleted.add(contact.contact_execution_id)
            fx.contacts.discard(contact.contact_execution_id)
            _new_contact(sc, item, contact.schedule_version, catalog, now, fx, new_id)
    if contact_type is not None:
        reject_overlaps(sc, fx, new_id)
    if procedure_id is not None:
        for activity in sc.dynamic:
            if activity.procedure_id == procedure_id:
                activity.invalid_reported = False
        report_invalid_dynamic(sc, catalog, fx, new_id)


def apply_dynamic_list(
    sc: Spacecraft, update: DynamicListUpdate, catalog: Catalog, fx: Effects, new_id: NewId
) -> None:
    """The spacecraft's list as passplan-administrator published it. New activities are
    listed; one left out is delisted (``removeListed``, or ``removeWhileExecuting`` while its
    task runs); activities that already left the list here don't come back."""
    if sc.list_version is not None and update.list_version < sc.list_version:
        return  # an older list
    sc.list_version = update.list_version
    fx.dynamic_list = True
    incoming = [a for a in update.activities if a.activity_id not in sc.removed]
    incoming_ids = {a.activity_id for a in update.activities}
    sc.removed = [a for a in sc.removed if a in incoming_ids]
    current = {a.activity_id: a for a in sc.dynamic}
    ordered: list[DynamicActivity] = []
    for item in incoming:
        known = current.pop(item.activity_id, None)
        if known is None:
            known = DynamicActivity(item.activity_id, item.procedure_id, dict(item.arguments))
        else:
            known.procedure_id, known.arguments = item.procedure_id, dict(item.arguments)
        ordered.append(known)
    for gone in current.values():
        if gone.state == "executing":
            gone.state = m.DYNAMIC_ACTIVITY.fire(gone.state, "ActivityDelist")[1]
            gone.removal_requested = True
            ordered.append(gone)  # leaves once its task completes
        # listed: removeListed, it leaves the list now
    sc.dynamic = ordered
    report_invalid_dynamic(sc, catalog, fx, new_id)


def report_invalid_dynamic(sc: Spacecraft, catalog: Catalog, fx: Effects, new_id: NewId) -> None:
    """``activity-invalid`` once for each listed activity whose procedure doesn't exist or
    was retired (REQ-005, TC-10): it is never started."""
    for activity in sc.dynamic:
        if catalog.procedure(activity.procedure_id) is None and not activity.invalid_reported:
            activity.invalid_reported = True
            fx.dynamic_list = True
            _alert(
                sc,
                fx,
                new_id,
                "activity-invalid",
                f"Dynamic activity {activity.activity_id}: procedure {activity.procedure_id} "
                "doesn't exist or was retired",
                {"activity_id": activity.activity_id, "procedure_id": activity.procedure_id},
            )


# ================================================================ command-control events


def _locate(sc: Spacecraft, execution_id: str) -> tuple[ContactExecution, Task] | None:
    for contact in sc.contacts.values():
        task = contact.task_of_execution(execution_id)
        if task is not None:
            return contact, task
    return None


def _current(
    sc: Spacecraft, execution_id: str, event_type: str
) -> tuple[ContactExecution, Task, Execution] | None:
    found = _locate(sc, execution_id)
    if found is None:
        _warn(
            "Task event for an unknown execution ignored",
            actions.EVENT_IGNORED,
            {"scid": sc.scid, "execution_id": execution_id, "cloudevent_type": event_type},
            "unknown-execution",
        )
        return None
    contact, task = found
    execution = contact.executions[execution_id]
    if task.current_execution_id != execution_id:
        _warn(
            "Task event for an execution that isn't current ignored (BD-56)",
            actions.EVENT_IGNORED,
            _labels(contact, task_id=task.task_id, execution_id=execution_id),
            "not-current",
        )
        return None
    return contact, task, execution


def _mirror(execution: Execution, trigger: str, **guards: Any) -> None:
    if m.TASK_EXECUTION.can_fire(execution.state, trigger, **guards):
        execution.state = m.TASK_EXECUTION.fire(execution.state, trigger, **guards)[1]


def _task_fire(contact: ContactExecution, task: Task, trigger: str, **guards: Any) -> str | None:
    """Fire a task transition; ``None`` (logged) if the model refuses it."""
    try:
        transition, task.state = m.TASK.fire(task.state, trigger, **guards)
    except m.InvalidTransitionError:
        log.debug(
            "Task event refused in this state",
            extra={
                "event.action": actions.TRANSITION_REFUSED,
                "labels": _labels(contact, task_id=task.task_id),
                "details": {"trigger": trigger, "state": task.state},
            },
        )
        return None
    return transition.name


def on_begin(sc: Spacecraft, begin: TaskBegin, now: datetime, fx: Effects) -> None:
    found = _current(sc, begin.execution_id, events.TASK_BEGIN)
    if found is None:
        return
    contact, task, execution = found
    _mirror(execution, "ScriptLoad")
    execution.step_count = begin.step_count
    execution.last_progress_at = now
    _task_fire(contact, task, "TaskBegin")
    fx.contacts.add(contact.contact_execution_id)


def on_advance(sc: Spacecraft, advance: TaskAdvance, now: datetime, fx: Effects) -> None:
    found = _current(sc, advance.execution_id, events.TASK_ADVANCE)
    if found is None:
        return
    contact, task, execution = found
    if m.top(execution.state) == "requested":
        _mirror(execution, "ScriptLoad")  # its task.begin was not seen
    _mirror(execution, "StepVerify", lastStep=False)
    execution.step = advance.step
    execution.step_count = advance.step_count
    execution.last_progress_at = now
    if task.state == "starting.waiting":
        _task_fire(contact, task, "TaskBegin")
    _task_fire(contact, task, "TaskAdvance")
    fx.contacts.add(contact.contact_execution_id)


def on_prompt(sc: Spacecraft, prompt: TaskPrompt, now: datetime, fx: Effects) -> None:
    """Prompts are answered from increment 6; until then the task waits for its bound."""
    found = _current(sc, prompt.execution_id, events.TASK_PROMPT_REQUEST)
    if found is None:
        return
    contact, task, execution = found
    _mirror(execution, "StepFail", promptDefined=True)
    execution.last_progress_at = now
    _task_fire(contact, task, "TaskPrompt")
    fx.contacts.add(contact.contact_execution_id)
    _info(
        "Prompt received; it waits for the task's bound",
        actions.PROMPT_RECEIVED,
        _labels(contact, task_id=task.task_id, execution_id=prompt.execution_id),
    )


def on_finish(sc: Spacecraft, finish: TaskFinish, now: datetime, fx: Effects) -> None:
    """The execution ended. It frees the spacecraft if it was commanding it, even after
    contact.stop (BD-59) and even if a retry replaced it; then the task applies it."""
    if sc.commanding_execution_id == finish.execution_id:
        sc.commanding = m.COMMANDING.fire(sc.commanding, "TaskFinish", sameExecution=True)[1]
        sc.commanding_execution_id = None
        fx.spacecraft = True
    found = _locate(sc, finish.execution_id)
    if found is not None:
        contact, _ = found
        execution = contact.executions[finish.execution_id]
        if not execution.finished:
            if finish.result == "pass":
                if m.top(execution.state) == "requested":
                    _mirror(execution, "ScriptLoad")
                _mirror(execution, "StepVerify", lastStep=True)
            elif finish.result == "fail":
                _mirror(execution, "ScriptFail")
                _mirror(execution, "StepFail")
            else:
                _mirror(execution, "TaskCancel")
            execution.result = finish.result
            execution.step = finish.step
            execution.failed_step = finish.failed_step
            execution.message = finish.message
            execution.finished_at = now
            fx.contacts.add(contact.contact_execution_id)
    current = _current(sc, finish.execution_id, events.TASK_FINISH)
    if current is None:
        return
    contact, task, _ = current
    if task.complete:
        return  # completed at contact.stop; the finish only frees the spacecraft
    if finish.result == "pass" and m.top(task.state) == "starting":
        _task_fire(contact, task, "TaskBegin")  # its task.begin was not seen
    name = _task_fire(contact, task, "TaskFinish", result=finish.result)
    if name is None:
        return
    if name == "passedBeforeCancel":
        reason = finish.message  # BD-60: it passed before the cancel took effect
    elif name == "cancelConfirmed":
        reason = task.cancel_reason or finish.message
    else:
        reason = finish.message
    failed_step = finish.failed_step if m.leaf(task.state) == "fail" else None
    _complete_task(sc, contact, task, now, fx, reason, failed_step)


# ================================================================ evaluate


def evaluate(sc: Spacecraft, catalog: Catalog, now: datetime, fx: Effects, new_id: NewId) -> None:
    """Do everything due at ``now`` for every contact execution of the spacecraft."""
    for contact in sorted(sc.contacts.values(), key=lambda c: (c.aos, c.contact_id)):
        if contact.phase in ("scheduled", "active"):
            _evaluate_contact(sc, contact, catalog, now, fx, new_id)


def next_due(sc: Spacecraft, now: datetime) -> datetime | None:
    """The next simulated time something may become due without an event."""
    times: list[datetime] = []
    for contact in sc.contacts.values():
        if contact.phase == "scheduled":
            times.append(contact.start_at)
        elif contact.phase == "active":
            times.append(contact.stop_at)
            times.extend(t for t in (contact.window_start, contact.window_end) if t)
            times.extend(_due_at(contact, a) for a in contact.activities if not a.complete)
            task = contact.open_task()
            if task is not None and m.top(task.state) != "cancelling":
                times.append(task.bound)
    later = [t for t in times if t > now]
    return min(later) if later else None


def _evaluate_contact(
    sc: Spacecraft,
    contact: ContactExecution,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> None:
    if contact.phase == "scheduled":
        if now < contact.start_at:
            return
        contact.state = m.CONTACT.fire(contact.state, "ContactStart")[1]
        fx.contacts.add(contact.contact_execution_id)
        fx.emit(events.CONTACT_START, ContactStart(**_ref(contact)))
        _info("Contact started", actions.CONTACT_STARTED, _labels(contact))
    if now >= contact.stop_at:
        _stop(sc, contact, now, fx)
        return
    for _ in range(MAX_STEPS_PER_EVALUATION):
        task = contact.open_task()
        if task is not None:
            if m.top(task.state) != "cancelling" and now >= task.bound:
                _cancel(contact, task, BOUND_REACHED, fx)
            return  # one task at a time per contact (REQ-032)
        if not _start_next(sc, contact, catalog, now, fx, new_id):
            return


def _ref(contact: ContactExecution) -> dict[str, str]:
    return {
        "scid": contact.scid,
        "contact_execution_id": contact.contact_execution_id,
        "contact_id": contact.contact_id,
    }


def _due_at(contact: ContactExecution, activity: Activity) -> datetime:
    """An AOS-phase activity is due at its earliest start; an LOS-phase one not before the
    dynamic window ends. A spacecraft activity never before AOS (REQ-026)."""
    due = activity.earliest_start
    if activity.phase == "los" and contact.window_end is not None:
        due = max(due, contact.window_end)
    if activity.scope == "spacecraft":
        due = max(due, contact.aos)
    return due


def _start_next(
    sc: Spacecraft,
    contact: ContactExecution,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> bool:
    """Start or settle the next thing in the three phases (CONOPS §4.3): AOS-phase template
    activities in order, then dynamic activities inside the window, then LOS-phase template
    activities. True if something changed and the next can be tried."""
    pending = [a for a in contact.activities if not a.complete]
    first_aos = next((a for a in pending if a.phase == "aos"), None)
    if first_aos is not None:
        return _try_template(sc, contact, first_aos, catalog, now, fx, new_id)
    if (
        contact.window_start is not None
        and contact.window_end is not None
        and contact.window_start <= now < contact.window_end
        and _try_dynamic(sc, contact, catalog, now, fx, new_id)
    ):
        return True
    first_los = next((a for a in pending if a.phase == "los"), None)
    if first_los is not None:
        return _try_template(sc, contact, first_los, catalog, now, fx, new_id)
    return False


def _checks(
    sc: Spacecraft,
    contact: ContactExecution,
    *,
    scope: str,
    expected_duration_s: float,
    bound: datetime,
    constraints: list[str],
    hazardous: bool,
    now: datetime,
) -> str | _Wait | None:
    """The pre-start checks (design.md §4.4): ``None`` to start, a reason to refuse, or
    :data:`WAIT` while another execution commands the spacecraft."""
    if hazardous:
        return APPROVAL_MISSING  # approvals come with increment 6 (REQ-023)
    if not time_fit(now, expected_duration_s, bound):
        return NO_LONGER_FITS
    if not in_scope(scope, contact, now):
        return f"outside its scope window ({scope})"
    if scope == "spacecraft" and sc.commanding != "free":
        return WAIT
    return check_constraints(constraints, sc.telemetry, now)


def _try_template(
    sc: Spacecraft,
    contact: ContactExecution,
    activity: Activity,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> bool:
    if now < _due_at(contact, activity):
        return False
    procedure = catalog.procedure(activity.procedure_id)
    if activity.invalid or procedure is None:
        outcome: str | _Wait | None = f"procedure {activity.procedure_id} doesn't exist"
    else:
        outcome = _checks(
            sc,
            contact,
            scope=activity.scope,
            expected_duration_s=activity.expected_duration_s,
            bound=activity.bound,
            constraints=activity.constraints,
            hazardous=activity.hazardous,
            now=now,
        )
    if isinstance(outcome, _Wait):
        return False
    fx.contacts.add(contact.contact_execution_id)
    if outcome is not None:
        activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ActivityDue", checksPass=False)[
            1
        ]
        activity.result, activity.reason = "cancelled", outcome
        _info(
            "Activity not started",
            actions.ACTIVITY_REFUSED,
            _labels(contact, activity_id=activity.activity_id),
            reason=outcome,
        )
        return True
    activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ActivityDue", checksPass=True)[1]
    task = _start_task(
        sc,
        contact,
        activity_id=activity.activity_id,
        kind="template",
        procedure_id=activity.procedure_id,
        arguments=activity.arguments,
        scope=activity.scope,
        bound=activity.bound,
        now=now,
        fx=fx,
        new_id=new_id,
    )
    activity.task_id = task.task_id
    return True


def _try_dynamic(
    sc: Spacecraft,
    contact: ContactExecution,
    catalog: Catalog,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> bool:
    """Select the first listed activity that passes its checks, skipping ahead past those
    that don't (REQ-035); each is selected at most once per contact (BD-77)."""
    if sc.dynamic_list_mode != "automated" or contact.window_end is None:
        return False
    for activity in sc.dynamic:
        if activity.state != "listed" or activity.activity_id in contact.dynamic_tried:
            continue
        procedure = catalog.procedure(activity.procedure_id)
        if procedure is None:
            continue  # invalid: never started (REQ-005)
        outcome = _checks(
            sc,
            contact,
            scope=procedure.scope,
            expected_duration_s=procedure.expected_duration_s,
            bound=contact.window_end,
            constraints=procedure.constraints,
            hazardous=procedure.hazardous,
            now=now,
        )
        if isinstance(outcome, _Wait):
            continue
        if outcome is not None:
            if contact.refusals.get(activity.activity_id) != outcome:
                contact.refusals[activity.activity_id] = outcome
                fx.contacts.add(contact.contact_execution_id)
                _info(
                    "Dynamic activity stays on the list",
                    actions.ACTIVITY_REFUSED,
                    _labels(contact, activity_id=activity.activity_id),
                    reason=outcome,
                )
            continue
        activity.state = m.DYNAMIC_ACTIVITY.fire(activity.state, "ActivitySelect")[1]
        contact.dynamic_tried.append(activity.activity_id)
        contact.refusals.pop(activity.activity_id, None)
        fx.dynamic_list = True
        _start_task(
            sc,
            contact,
            activity_id=activity.activity_id,
            kind="dynamic",
            procedure_id=activity.procedure_id,
            arguments=activity.arguments,
            scope=procedure.scope,
            bound=contact.window_end,
            now=now,
            fx=fx,
            new_id=new_id,
        )
        return True
    return False


def _start_task(
    sc: Spacecraft,
    contact: ContactExecution,
    *,
    activity_id: str,
    kind: str,
    procedure_id: str,
    arguments: dict[str, Any],
    scope: str,
    bound: datetime,
    now: datetime,
    fx: Effects,
    new_id: NewId,
) -> Task:
    """Create the task and its first execution, and publish task.execute (REQ-030)."""
    task = Task(
        task_id=new_id(),
        contact_execution_id=contact.contact_execution_id,
        activity_id=activity_id,
        kind=kind,
        scid=sc.scid,
        procedure_id=procedure_id,
        scope=scope,
        bound=bound,
        started_at=now,
    )
    execution = Execution(execution_id=new_id(), task_id=task.task_id, requested_at=now)
    execution.last_progress_at = now
    task.current_execution_id = execution.execution_id
    task.executions.append(execution.execution_id)
    contact.tasks.append(task)
    contact.executions[execution.execution_id] = execution
    fx.contacts.add(contact.contact_execution_id)
    fx.emit(
        events.TASK_EXECUTE,
        TaskExecute(
            scid=sc.scid,
            task_id=task.task_id,
            execution_id=execution.execution_id,
            procedure_id=procedure_id,
            arguments=arguments,
            activity_id=activity_id,
            kind=kind,  # type: ignore[arg-type]
            contact_execution_id=contact.contact_execution_id,
        ),
    )
    if scope == "spacecraft":
        sc.commanding = m.COMMANDING.fire(sc.commanding, "TaskExecute", scopeSpacecraft=True)[1]
        sc.commanding_execution_id = execution.execution_id
        fx.spacecraft = True
    _info(
        "Task started",
        actions.TASK_STARTED,
        _labels(
            contact,
            activity_id=activity_id,
            task_id=task.task_id,
            execution_id=execution.execution_id,
            procedure_id=procedure_id,
        ),
        kind=kind,
    )
    return task


def _cancel(contact: ContactExecution, task: Task, reason: str, fx: Effects) -> None:
    """``CancelCommand``: publish task.cancel; the task completes once command-control
    confirms (REQ-039)."""
    if _task_fire(contact, task, "CancelCommand") is None:
        return
    task.cancel_reason = reason
    fx.contacts.add(contact.contact_execution_id)
    _publish_cancel(contact, task, reason, fx)


def _publish_cancel(contact: ContactExecution, task: Task, reason: str, fx: Effects) -> None:
    fx.emit(
        events.TASK_CANCEL,
        TaskCancel(
            scid=contact.scid,
            task_id=task.task_id,
            execution_id=task.current_execution_id,
            reason=reason,
        ),
    )
    _info(
        "Task cancel sent",
        actions.TASK_CANCELLED,
        _labels(contact, task_id=task.task_id, execution_id=task.current_execution_id),
        reason=reason,
    )


def _complete_task(
    sc: Spacecraft,
    contact: ContactExecution,
    task: Task,
    now: datetime,
    fx: Effects,
    reason: str,
    failed_step: int | None,
) -> None:
    """The task reached ``complete``: publish task.complete and settle its activity."""
    result = m.leaf(task.state)
    task.result, task.reason, task.failed_step, task.finished_at = (
        result,
        reason,
        failed_step,
        now,
    )
    fx.contacts.add(contact.contact_execution_id)
    fx.emit(
        events.TASK_COMPLETE,
        TaskComplete(
            scid=sc.scid,
            task_id=task.task_id,
            activity_id=task.activity_id,
            kind=task.kind,  # type: ignore[arg-type]
            contact_id=contact.contact_id,
            contact_execution_id=contact.contact_execution_id,
            result=result,  # type: ignore[arg-type]
            failed_step=failed_step,
            reason=reason[:500],
            executions=list(task.executions),
        ),
    )
    labels = _labels(contact, activity_id=task.activity_id, task_id=task.task_id)
    extra: dict[str, Any] = {
        "event.action": actions.TASK_COMPLETED,
        "event.outcome": "success" if result == "pass" else "failure",
        "labels": labels,
        "details": {"result": result},
    }
    if result != "pass":
        extra["event.reason"] = reason
    log.log(logging.INFO if result == "pass" else logging.WARNING, "Task completed", extra=extra)
    if task.kind == "template":
        activity = contact.activity(task.activity_id)
        if activity is not None and activity.state == "executing":
            activity.state = m.TEMPLATE_ACTIVITY.fire(
                activity.state, "TaskComplete", result=result
            )[1]
            activity.result, activity.reason = result, reason
        return
    dynamic = sc.dynamic_activity(task.activity_id)
    if dynamic is None or dynamic.state != "executing":
        return
    transition, dynamic.state = m.DYNAMIC_ACTIVITY.fire(
        dynamic.state, "TaskComplete", result=result, removalRequested=dynamic.removal_requested
    )
    fx.dynamic_list = True
    if transition.name == "passed":
        fx.emit(
            events.ACTIVITY_COMPLETE,
            ActivityComplete(
                scid=sc.scid,
                activity_id=dynamic.activity_id,
                procedure_id=dynamic.procedure_id,
                contact_id=contact.contact_id,
                task_id=task.task_id,
            ),
        )
        _info("Dynamic activity complete", actions.ACTIVITY_COMPLETED, labels)
    if dynamic.state == "removed":
        sc.dynamic.remove(dynamic)
        sc.removed.append(dynamic.activity_id)


def _stop(sc: Spacecraft, contact: ContactExecution, now: datetime, fx: Effects) -> None:
    """``contact.stop`` at LOS + 2 min: unfinished tasks complete as cancelled, planned
    activities are unresolved, and the contact is graded (REQ-036, REQ-047)."""
    fx.contacts.add(contact.contact_execution_id)
    fx.emit(events.CONTACT_STOP, ContactStop(**_ref(contact)))
    task = contact.open_task()
    if task is not None:
        if m.top(task.state) != "cancelling" and now >= task.bound:
            _cancel(contact, task, BOUND_REACHED, fx)  # a ground task's bound is contact.stop
        reason = task.cancel_reason or CONTACT_STOPPED
        name = _task_fire(contact, task, "ContactStop")
        if name in ("stopStarting", "stopRunning"):
            task.cancel_reason = reason
            _publish_cancel(contact, task, reason, fx)
        if name is not None:
            _complete_task(sc, contact, task, now, fx, reason, None)
    for activity in contact.activities:
        if activity.state == "planned":
            activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ContactStop")[1]
            activity.result = "cancelled"
            activity.reason = "not started before contact.stop"
    passed, why = grade(contact)
    contact.state = m.CONTACT.fire(
        contact.state, "ContactStop", pausedWithNoTaskRun=False, gradedPass=passed
    )[1]
    contact.result, contact.reason = m.leaf(contact.state), why
    fx.emit(
        events.CONTACT_COMPLETE,
        ContactComplete(
            **_ref(contact),
            result=contact.result,  # type: ignore[arg-type]
            reason=why[:500],
            activities=[
                ActivityGrade(
                    activity_id=a.activity_id,
                    result=a.result or "cancelled",  # type: ignore[arg-type]
                    reason=a.reason[:500] if a.reason else None,
                )
                for a in contact.activities
            ],
        ),
    )
    log.log(
        logging.INFO if passed else logging.WARNING,
        "Contact complete",
        extra={
            "event.action": actions.CONTACT_COMPLETED,
            "event.outcome": "success" if passed else "failure",
            "labels": _labels(contact),
            "details": {"result": contact.result, "reason": why},
        },
    )


def active_contacts(sc: Spacecraft) -> Iterable[ContactExecution]:
    return (c for c in sc.contacts.values() if c.phase == "active")
