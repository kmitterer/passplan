"""The rules that run one spacecraft's contacts (design.md §4.2 to §4.4).

Pure functions on a :class:`~passplan_executive.domain.Spacecraft`, called with a
:class:`Ctx`: ``now`` (simulated) is passed in, and every change is noted in its
:class:`Effects`: the events to publish and what to save. The caller saves both in one
transaction (outbox, REQ-061).

- :func:`apply_schedule`: ContactBuilder (REQ-001 to REQ-009).
- :func:`apply_dynamic_list`, :func:`apply_catalog`: lists and catalog changes.
- :func:`on_begin`, :func:`on_advance`, :func:`on_prompt`, :func:`on_finish`: command-control's
  task events for the current execution of a task (BD-56).
- :func:`evaluate`: everything due at ``now``: contact start and stop, the three phases, one
  task at a time, bounds, the watchdog, grading, and deleting contact executions finished
  7 days ago; :func:`next_due` says when to evaluate again.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from contracts import (
    ActivityComplete,
    ActivityGrade,
    AlertRaise,
    ApprovalRequest,
    ContactComplete,
    ContactReject,
    ContactRequest,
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
    TaskPromptNotice,
    TaskRecover,
    TaskStall,
    events,
    format_time,
)
from service_kit import actions
from service_kit.logs import LABEL_KEYS

from passplan_executive import codes
from passplan_executive import machines as m
from passplan_executive.domain import (
    APPROVAL_DENIED,
    APPROVAL_LEAD,
    APPROVAL_MISSING,
    BOUND_REACHED,
    CONTACT_STOPPED,
    NO_LONGER_FITS,
    PAUSED,
    SCHEDULE_REPLACED,
    SPC_LOAD,
    WATCHED,
    Activity,
    Catalog,
    ContactExecution,
    DynamicActivity,
    DynamicApproval,
    Execution,
    Procedure,
    Spacecraft,
    Task,
    UploadedLoad,
    absolute,
    build_activities,
    check_constraints,
    grade,
    in_scope,
    reason_code,
    time_fit,
)

log = logging.getLogger(__name__)

NewId = Callable[[], str]
MAX_STEPS_PER_EVALUATION = 100
CANCEL_SENT = ("cancelling", "retrying")
"""Task states whose execution was already sent ``task.cancel``: the bound sends no other;
a retry past its bound fails its checks when the finish comes (BD-85)."""
"""A guard against a rule that keeps firing: far more than one contact ever needs."""


@dataclass
class Outgoing:
    event_type: str
    payload: Payload
    traceparent: str | None = None
    """W3C trace context for the event; without one the current span's is used."""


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
    forecast: bool = False
    """The spacecraft's forecast must be computed again (REQ-055): a schedule, template,
    list or task result changed, or a contact started or stopped. Not saved."""

    def emit(self, event_type: str, payload: Payload, traceparent: str | None = None) -> None:
        self.events.append(Outgoing(event_type, payload, traceparent))

    @property
    def empty(self) -> bool:
        return not (
            self.events or self.contacts or self.deleted or self.spacecraft or self.dynamic_list
        )


@dataclass
class Ctx:
    """One change to one spacecraft: its state, the catalog, the simulated time, how to make
    IDs, and the effects so far."""

    sc: Spacecraft
    catalog: Catalog
    now: datetime
    new_id: NewId
    fx: Effects = field(default_factory=Effects)
    new_trace_id: NewId = field(default=lambda: secrets.token_hex(16))
    """A new W3C trace ID (32 hex digits) for each task."""

    def emit(self, event_type: str, payload: Payload, traceparent: str | None = None) -> None:
        self.fx.emit(event_type, payload, traceparent)

    def touch(self, contact: ContactExecution) -> None:
        self.fx.contacts.add(contact.contact_execution_id)


def task_traceparent(ctx: Ctx, contact: ContactExecution, task: Task) -> str:
    """The traceparent for an event about ``task``: the task's own trace (one per task, kept
    across restarts), with a new span ID for each event (design.md §2.1, §6.3)."""
    if task.trace_id is None:  # a task saved before trace IDs were kept
        task.trace_id = ctx.new_trace_id()
        ctx.touch(contact)
    return f"00-{task.trace_id}-{secrets.token_hex(8)}-01"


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


def _extra(
    action: str, labels: dict[str, str], reason: str | None, details: dict[str, Any]
) -> dict[str, Any]:
    """Log fields: ``event.reason`` is a short code, the reason's text goes in ``details``."""
    extra: dict[str, Any] = {"event.action": action, "labels": labels}
    code = reason_code(reason)
    if code is not None:
        extra["event.reason"] = code
        if reason != code:
            details = {**details, "reason": reason}
    if details:
        extra["details"] = details
    return extra


def _info(
    message: str, action: str, labels: dict[str, str], *, reason: str | None = None, **details: Any
) -> None:
    log.info(message, extra=_extra(action, labels, reason, details))


def _warn(
    message: str, action: str, labels: dict[str, str], reason: str | None = None, **details: Any
) -> None:
    log.warning(message, extra=_extra(action, labels, reason, details))


def _alert(
    ctx: Ctx,
    code: str,
    message: str,
    refs: dict[str, str],
    *,
    severity: str = "warning",
    traceparent: str | None = None,
) -> None:
    alert = AlertRaise(
        scid=ctx.sc.scid,
        alert_id=ctx.new_id(),
        code=code,
        severity=severity,
        message=message[:500],
        refs=refs,
    )
    ctx.emit(events.ALERT_RAISE, alert, traceparent)
    labels = {"scid": ctx.sc.scid} | {k: v for k, v in refs.items() if k in LABEL_KEYS}
    others = {k: v for k, v in refs.items() if k not in LABEL_KEYS}
    _warn("Alert raised", actions.ALERT_RAISED, labels, code, alert_id=alert.alert_id, **others)


def ref(contact: ContactExecution) -> dict[str, str]:
    return {
        "scid": contact.scid,
        "contact_execution_id": contact.contact_execution_id,
        "contact_id": contact.contact_id,
    }


# ================================================================ ContactBuilder


def apply_schedule(ctx: Ctx, update: ContactScheduleUpdate) -> None:
    """Compare a schedule snapshot with the spacecraft's contact executions (BD-08):
    create new ones, update scheduled ones in place, cancel those left out; active ones
    finish as they started (REQ-003). Then reject overlaps (BD-09) and contact types without
    a template (REQ-004)."""
    sc = ctx.sc
    sc.schedule_version = update.schedule_version
    ctx.fx.spacecraft = True
    ctx.fx.forecast = True
    incoming = {c.contact_id for c in update.contacts}
    for contact in list(sc.contacts.values()):
        if contact.phase == "scheduled" and contact.contact_id not in incoming:
            contact.state = m.CONTACT.fire(contact.state, "ContactCancel")[1]
            contact.reason, contact.cancelled_at = SCHEDULE_REPLACED, ctx.now
            ctx.touch(contact)
            _info(
                "Contact cancelled by the schedule",
                actions.CONTACT_CANCELLED,
                _labels(contact),
                reason=SCHEDULE_REPLACED,
            )
    built = 0
    for item in sorted(update.contacts, key=lambda c: (c.aos, c.contact_id)):
        existing = sc.by_contact_id(item.contact_id)
        if existing is None:
            _new_contact(ctx, item, update.schedule_version)
            built += 1
        elif existing.phase == "scheduled":
            existing.schedule_version = update.schedule_version
            ctx.touch(existing)
            if _changed(existing, item):
                existing.aos, existing.los = item.aos, item.los
                existing.antenna, existing.contact_type = item.antenna, item.contact_type
                _build(ctx, existing)
        elif existing.phase == "cancelled" or (
            existing.phase == "rejected" and _changed(existing, item)
        ):
            # Back in the schedule, or changed after its rejection: a new contact execution.
            _replace(ctx, existing, item, update.schedule_version)
            built += 1
        elif existing.phase == "rejected":
            # Unchanged and still rejected: in the latest schedule (BD-105).
            existing.schedule_version = update.schedule_version
            ctx.touch(existing)
    built += recheck_overlap_rejections(ctx)
    reject_overlaps(ctx)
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


def _replace(
    ctx: Ctx, old: ContactExecution, item: ScheduledContact, schedule_version: int
) -> None:
    del ctx.sc.contacts[old.contact_execution_id]
    ctx.fx.deleted.add(old.contact_execution_id)
    ctx.fx.contacts.discard(old.contact_execution_id)
    _new_contact(ctx, item, schedule_version)


def _new_contact(ctx: Ctx, item: ScheduledContact, schedule_version: int) -> ContactExecution:
    contact = ContactExecution(
        contact_execution_id=ctx.new_id(),
        scid=ctx.sc.scid,
        contact_id=item.contact_id,
        schedule_version=schedule_version,
        contact_type=item.contact_type,
        antenna=item.antenna,
        aos=item.aos,
        los=item.los,
    )
    ctx.sc.contacts[contact.contact_execution_id] = contact
    _build(ctx, contact)
    return contact


def _build(ctx: Ctx, contact: ContactExecution) -> None:
    """(Re)build a scheduled contact's activities from its template (REQ-001, REQ-002)."""
    ctx.touch(contact)
    template = ctx.catalog.template(contact.contact_type)
    if template is None:
        contact.activities = []
        contact.template_version = None
        contact.window_start = contact.window_end = None
        _reject(ctx, contact, "template-missing")
        return
    contact.template_version = template.version
    window = template.document.dynamic_window
    contact.window_start = absolute(window.start, contact.aos, contact.los)
    contact.window_end = absolute(window.end, contact.aos, contact.los)
    before = {a.activity_id: a for a in contact.activities}
    contact.activities = build_activities(template, ctx.catalog, contact.aos, contact.los)
    for activity in contact.activities:
        old = before.get(activity.activity_id)
        if (
            old is not None
            and activity.hazardous
            and (old.procedure_id, old.earliest_start)
            == (activity.procedure_id, activity.earliest_start)
        ):
            # The same activity at the same time: its approval request still stands.
            activity.approval_id, activity.approval = old.approval_id, old.approval
    for activity in contact.activities:
        if activity.invalid:
            _alert(
                ctx,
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
    ctx: Ctx, contact: ContactExecution, reason: str, overlapped: ContactExecution | None = None
) -> None:
    contact.state = m.CONTACT.fire(contact.state, "ContactReject")[1]
    contact.reason = (
        f"{OVERLAP_REASON}{overlapped.contact_id}"
        if overlapped is not None
        else f"no template for contact type {contact.contact_type}"
    )
    ctx.touch(contact)
    ctx.emit(
        events.CONTACT_REJECT,
        ContactReject(
            **ref(contact),
            reason=reason,
            overlapped_contact_id=overlapped.contact_id if overlapped else None,
        ),
    )
    refs = {"contact_id": contact.contact_id}
    if overlapped is not None:
        refs["overlapped_contact_id"] = overlapped.contact_id
    code = "contact-rejected" if overlapped is not None else "template-missing"
    _alert(ctx, code, f"Contact {contact.contact_id} rejected: {contact.reason}", refs)


OVERLAP_REASON = "overlaps contact "
"""The start of the reason of a contact rejected for an overlap (BD-09)."""
MIN_GAP = timedelta(0)
"""REQ-009's minimum gap from one contact's LOS to the next one's AOS (a gap equal to it is
accepted)."""


def _overlap(a: ContactExecution, b: ContactExecution) -> bool:
    """The later AOS minus the earlier LOS is less than the minimum gap (REQ-009)."""
    first, second = sorted((a, b), key=lambda c: (c.aos, c.contact_id))
    return second.aos - first.los < MIN_GAP


def recheck_overlap_rejections(ctx: Ctx) -> int:
    """BD-105 (RecheckOverlapRejection, REQ-009): a rejection for an overlap holds only while
    the overlap does. Each contact rejected for an overlap, in the latest schedule, whose
    contact.start is ahead and which no scheduled, active or complete contact of the
    spacecraft overlaps (other rejected ones don't count) gets a new scheduled contact
    execution; nothing is published for it. Run before :func:`reject_overlaps`, which
    rejects the later of two restored contacts that overlap each other again. How many
    came back."""
    sc = ctx.sc
    kept = [c for c in sc.contacts.values() if c.phase in ("scheduled", "active", "complete")]
    back = [
        c
        for c in sc.contacts.values()
        if c.phase == "rejected"
        and (c.reason or "").startswith(OVERLAP_REASON)
        and c.schedule_version == sc.schedule_version
        and c.start_at > ctx.now
        and not any(_overlap(c, k) for k in kept)
    ]
    for contact in sorted(back, key=lambda c: (c.aos, c.contact_id)):
        item = ScheduledContact(
            contact_id=contact.contact_id,
            antenna=contact.antenna,
            aos=contact.aos,
            los=contact.los,
            contact_type=contact.contact_type,
        )
        _replace(ctx, contact, item, contact.schedule_version)
        _info(
            "Contact accepted again: its overlap is gone",
            actions.CONTACTS_BUILT,
            {"scid": sc.scid, "contact_id": contact.contact_id},
            reason="overlap-gone",
        )
    return len(back)


def reject_overlaps(ctx: Ctx) -> None:
    """BD-09: a scheduled contact whose AOS is before the LOS of the previous contact of its
    spacecraft is rejected, the later AOS of the two (LOS1 <= AOS2 is accepted). Contacts
    already active or complete are never rejected, but count as previous contacts."""
    kept = [c for c in ctx.sc.contacts.values() if c.phase in ("scheduled", "active", "complete")]
    previous: ContactExecution | None = None
    for contact in sorted(kept, key=lambda c: (c.aos, c.contact_id)):
        if previous is not None and contact.aos < previous.los and contact.phase == "scheduled":
            _reject(ctx, contact, "overlap", overlapped=previous)
            continue
        if previous is None or contact.los > previous.los:
            previous = contact


# ================================================================ catalog and lists


def apply_catalog(
    ctx: Ctx, *, contact_type: str | None = None, procedure_id: str | None = None
) -> None:
    """A template or procedure changed: rebuild the scheduled contact executions that use it
    (REQ-007). Active ones are unchanged. A contact rejected for want of a template gets a
    new contact execution once one exists. Listed dynamic activities are checked again."""
    ctx.fx.forecast = True
    for contact in list(ctx.sc.contacts.values()):
        uses = (contact_type is not None and contact.contact_type == contact_type) or (
            procedure_id is not None
            and any(a.procedure_id == procedure_id for a in contact.activities)
        )
        if not uses:
            continue
        if contact.phase == "scheduled":
            _build(ctx, contact)
        elif (
            contact.phase == "rejected"
            and contact.template_version is None
            and contact.start_at > ctx.now
            and ctx.catalog.template(contact.contact_type) is not None
        ):
            item = ScheduledContact(
                contact_id=contact.contact_id,
                antenna=contact.antenna,
                aos=contact.aos,
                los=contact.los,
                contact_type=contact.contact_type,
            )
            _replace(ctx, contact, item, contact.schedule_version)
    if contact_type is not None:
        recheck_overlap_rejections(ctx)
        reject_overlaps(ctx)
    if procedure_id is not None:
        for activity in ctx.sc.dynamic:
            if activity.procedure_id == procedure_id:
                activity.invalid_reported = False
        report_invalid_dynamic(ctx)


def apply_dynamic_list(ctx: Ctx, update: DynamicListUpdate) -> None:
    """The spacecraft's list as passplan-administrator published it. New activities are
    listed; one left out is delisted (``removeListed``, or ``removeWhileExecuting`` while its
    task runs); activities that already left the list here don't come back."""
    sc = ctx.sc
    if sc.list_version is not None and update.list_version < sc.list_version:
        return  # an older list
    sc.list_version = update.list_version
    ctx.fx.dynamic_list = True
    ctx.fx.forecast = True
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
        known.added_at = item.added_at
        ordered.append(known)
    for gone in current.values():
        if gone.state == "executing":
            gone.state = m.DYNAMIC_ACTIVITY.fire(gone.state, "ActivityDelist")[1]
            gone.removal_requested = True
            ordered.append(gone)  # leaves once its task completes
        # listed: removeListed, it leaves the list now
    sc.dynamic = ordered
    report_invalid_dynamic(ctx)


def report_invalid_dynamic(ctx: Ctx) -> None:
    """``activity-invalid`` once for each listed activity whose procedure doesn't exist or
    was retired (REQ-005, TC-10): it is never started."""
    for activity in ctx.sc.dynamic:
        if ctx.catalog.procedure(activity.procedure_id) is None and not activity.invalid_reported:
            activity.invalid_reported = True
            ctx.fx.dynamic_list = True
            _alert(
                ctx,
                "activity-invalid",
                f"Dynamic activity {activity.activity_id}: procedure {activity.procedure_id} "
                "doesn't exist or was retired",
                {"activity_id": activity.activity_id, "procedure_id": activity.procedure_id},
            )


# ================================================================ command-control events


def locate(sc: Spacecraft, execution_id: str) -> tuple[ContactExecution, Task] | None:
    """The contact execution and task an execution belongs to."""
    for contact in sc.contacts.values():
        task = contact.task_of_execution(execution_id)
        if task is not None:
            return contact, task
    return None


def _current(
    sc: Spacecraft, execution_id: str, event_type: str
) -> tuple[ContactExecution, Task, Execution] | None:
    found = locate(sc, execution_id)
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
            "Task event for an execution that isn't current ignored",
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


def on_begin(ctx: Ctx, begin: TaskBegin) -> None:
    found = _current(ctx.sc, begin.execution_id, events.TASK_BEGIN)
    if found is None:
        return
    contact, task, execution = found
    _mirror(execution, "ScriptLoad")
    execution.step_count = begin.step_count
    execution.last_progress_at = ctx.now
    since = task.watch_since
    if _task_fire(contact, task, "TaskBegin") == "begunAfterStall":
        _recover(ctx, contact, task, since)
    task.watch_since = ctx.now
    ctx.touch(contact)


def on_advance(ctx: Ctx, advance: TaskAdvance) -> None:
    found = _current(ctx.sc, advance.execution_id, events.TASK_ADVANCE)
    if found is None:
        return
    contact, task, execution = found
    if m.top(execution.state) == "requested":
        _mirror(execution, "ScriptLoad")  # its task.begin was not seen
    _mirror(execution, "StepVerify", lastStep=False)
    execution.step = advance.step
    execution.step_count = advance.step_count
    execution.last_progress_at = ctx.now
    since = task.watch_since
    recovered = False
    if m.top(task.state) == "starting":  # its task.begin was not seen
        recovered = _task_fire(contact, task, "TaskBegin") == "begunAfterStall"
    if _task_fire(contact, task, "TaskAdvance") == "recover":
        recovered = True
    if recovered:
        _recover(ctx, contact, task, since)
    task.watch_since = ctx.now
    ctx.touch(contact)


def on_prompt(ctx: Ctx, prompt: TaskPrompt) -> None:
    """The current execution prompts: publish ``task.prompt`` for the UI (REQ-042). Prompts
    are answered from increment 6; until then the task waits for its bound. A prompt while
    the task isn't running (a cancel is under way) isn't published."""
    found = _current(ctx.sc, prompt.execution_id, events.TASK_PROMPT_REQUEST)
    if found is None:
        return
    contact, task, execution = found
    if prompt.failed_step is None:
        _mirror(execution, "ScriptPrompt")  # promptWithoutFailure (BD-104)
    else:
        _mirror(execution, "StepFail", promptDefined=True)  # prompt
    execution.last_progress_at = ctx.now
    since = task.watch_since
    name = _task_fire(contact, task, "TaskPrompt")
    if name is None:
        return
    if name == "promptAfterStall":
        _recover(ctx, contact, task, since)
    task.watch_since = ctx.now
    task.prompt_id, task.prompt_text = prompt.prompt_id, prompt.text
    task.prompt_failed_step = prompt.failed_step
    ctx.touch(contact)
    ctx.emit(
        events.TASK_PROMPT,
        TaskPromptNotice(
            scid=prompt.scid,
            task_id=task.task_id,
            execution_id=prompt.execution_id,
            prompt_id=prompt.prompt_id,
            failed_step=prompt.failed_step,
            text=prompt.text,
        ),
        task_traceparent(ctx, contact, task),
    )
    _info(
        "Prompt published; the task waits for a response or its bound",
        actions.PROMPT_RECEIVED,
        _labels(
            contact,
            task_id=task.task_id,
            execution_id=prompt.execution_id,
            prompt_id=prompt.prompt_id,
        ),
    )


def _recover(ctx: Ctx, contact: ContactExecution, task: Task, since: datetime | None) -> None:
    """A stalled task goes on: ``task.recover`` with the stall's ``since`` (BD-43)."""
    ctx.emit(
        events.TASK_RECOVER,
        TaskRecover(
            scid=contact.scid,
            task_id=task.task_id,
            execution_id=task.current_execution_id,
            since=since or ctx.now,
        ),
        task_traceparent(ctx, contact, task),
    )
    _info(
        "Task recovered",
        actions.TASK_RECOVERED,
        _labels(contact, task_id=task.task_id, execution_id=task.current_execution_id),
    )


def _watch(ctx: Ctx, contact: ContactExecution, task: Task) -> None:
    """The watchdog (REQ-031): 30 s (simulated) without task.begin, progress or the
    task.finish that confirms a cancel makes the task stalled and publishes ``task.stall``
    once. The task doesn't fail and its bound still applies (BD-43)."""
    due = task.watchdog_due()
    if due is None or ctx.now < due:
        return
    waiting_for = WATCHED[task.state]
    if _task_fire(contact, task, "Watchdog") is None:
        return
    ctx.touch(contact)
    ctx.emit(
        events.TASK_STALL,
        TaskStall(
            scid=contact.scid,
            task_id=task.task_id,
            execution_id=task.current_execution_id,
            since=task.watch_since or due,
            waiting_for=waiting_for,
        ),
        task_traceparent(ctx, contact, task),
    )
    _warn(
        "Task stalled",
        actions.TASK_STALLED,
        _labels(contact, task_id=task.task_id, execution_id=task.current_execution_id),
        f"waiting-for-{waiting_for}",
    )


def on_finish(ctx: Ctx, finish: TaskFinish) -> None:
    """The execution ended. It frees the spacecraft if it was commanding it, even after
    contact.stop (BD-59) and even if a retry replaced it; then the task applies it."""
    sc = ctx.sc
    if sc.commanding_execution_id == finish.execution_id:
        sc.commanding = m.COMMANDING.fire(sc.commanding, "TaskFinish", sameExecution=True)[1]
        sc.commanding_execution_id = None
        ctx.fx.spacecraft = True
    _record_finish(ctx, finish)
    current = _current(sc, finish.execution_id, events.TASK_FINISH)
    if current is None:
        return
    contact, task, _ = current
    if task.complete:
        return  # completed at contact.stop; the finish only frees the spacecraft
    if m.top(task.state) == "retrying":
        _retry_finished(ctx, contact, task)
        return
    if finish.result == "pass" and m.top(task.state) == "starting":
        _task_fire(contact, task, "TaskBegin")  # its task.begin was not seen
    name = _task_fire(contact, task, "TaskFinish", result=finish.result)
    if name is None:
        return
    # passedBeforeCancel: it passed before the cancel took effect (BD-60)
    reason = (task.cancel_reason or finish.message) if name == "cancelConfirmed" else finish.message
    failed_step = finish.failed_step if m.leaf(task.state) == "fail" else None
    _complete_task(ctx, contact, task, reason, failed_step)


def _retry_finished(ctx: Ctx, contact: ContactExecution, task: Task) -> None:
    """The execution a retry cancelled has finished (BD-56): the pre-start checks run again
    (BD-85). If they pass, a new execution of the same task starts; else the task completes
    as cancelled."""
    refusal = retry_checks(ctx, contact, task)
    since = task.watch_since
    name = _task_fire(contact, task, "TaskFinish", retryChecksPass=refusal is None)
    if name is None:
        return
    if name in ("retryConfirmed", "retryConfirmedAfterStall"):
        if name == "retryConfirmedAfterStall":
            _recover(ctx, contact, task, since)
        task.cancel_reason = None
        _execute(ctx, contact, task, arguments_of(ctx.sc, contact, task))
        return
    why = refusal.text if refusal is not None else "the checks failed"
    _complete_task(ctx, contact, task, f"retry refused: {why}", None)


def _record_finish(ctx: Ctx, finish: TaskFinish) -> None:
    """The execution's own record (TaskExecutionStates), current or not."""
    found = locate(ctx.sc, finish.execution_id)
    if found is None:
        return
    contact = found[0]
    execution = contact.executions[finish.execution_id]
    if execution.finished:
        return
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
    execution.finished_at = ctx.now
    ctx.touch(contact)


# ================================================================ evaluate


def evaluate(ctx: Ctx) -> None:
    """Do everything due at ``now`` for every contact execution of the spacecraft."""
    for contact in sorted(ctx.sc.contacts.values(), key=lambda c: (c.aos, c.contact_id)):
        if contact.phase in ("scheduled", "active"):
            _evaluate_contact(ctx, contact)
    loads_at_risk(ctx)
    load_not_active(ctx)
    purge(ctx)


def purge(ctx: Ctx) -> None:
    """Delete contact executions that finished 7 days (simulated) ago (REQ-052)."""
    for contact in list(ctx.sc.contacts.values()):
        if contact.finished and ctx.now >= contact.delete_at:
            del ctx.sc.contacts[contact.contact_execution_id]
            ctx.fx.deleted.add(contact.contact_execution_id)
            ctx.fx.contacts.discard(contact.contact_execution_id)
            _info("Contact execution deleted", actions.CONTACT_DELETED, _labels(contact))


def next_due(sc: Spacecraft, now: datetime) -> datetime | None:
    """The next simulated time something may become due without an event."""
    times: list[datetime] = []
    for contact in sc.contacts.values():
        if contact.phase == "scheduled":
            times.append(contact.start_at)
            if _approvals_to_request(contact) or not contact.dynamic_approvals_requested:
                times.append(contact.start_at - APPROVAL_LEAD)
        elif contact.phase == "active":
            times.append(contact.stop_at)
            times.extend(t for t in (contact.window_start, contact.window_end) if t)
            times.extend(due_at(contact, a) for a in contact.activities if not a.complete)
            times.extend(
                a.earliest_start for a in contact.activities if a.hazardous and a.state == "planned"
            )
            task = contact.open_task()
            if task is not None and m.top(task.state) not in CANCEL_SENT:
                times.append(task.bound)
            watchdog = task.watchdog_due() if task is not None else None
            if watchdog is not None:
                times.append(watchdog)
        else:
            times.append(contact.delete_at)
    later = [t for t in times if t > now]
    return min(later) if later else None


def _evaluate_contact(ctx: Ctx, contact: ContactExecution) -> None:
    if contact.phase == "scheduled":
        if ctx.now >= contact.start_at - APPROVAL_LEAD:
            _request_approvals(ctx, contact)
        if ctx.now < contact.start_at:
            return
        contact.state = m.CONTACT.fire(contact.state, "ContactStart")[1]
        ctx.touch(contact)
        ctx.fx.forecast = True
        ctx.emit(events.CONTACT_START, ContactStart(**ref(contact)))
        _info("Contact started", actions.CONTACT_STARTED, _labels(contact))
        _request_approvals(ctx, contact)
    if ctx.now >= contact.stop_at:
        _stop(ctx, contact)
        return
    _approval_deadlines(ctx, contact)
    for _ in range(MAX_STEPS_PER_EVALUATION):
        task = contact.open_task()
        if task is not None:
            if m.top(task.state) not in CANCEL_SENT and ctx.now >= task.bound:
                _cancel(ctx, contact, task, BOUND_REACHED)
            _watch(ctx, contact, task)
            return  # one task at a time per contact (REQ-032)
        if contact.held or ctx.sc.paused:
            return  # automation starts nothing (BD-21, BD-44)
        if not _start_next(ctx, contact):
            return


def due_at(contact: ContactExecution, activity: Activity) -> datetime:
    """An AOS-phase activity is due at its earliest start; an LOS-phase one not before the
    dynamic window ends. A spacecraft activity never before AOS (REQ-026)."""
    due = activity.earliest_start
    if activity.phase == "los" and contact.window_end is not None:
        due = max(due, contact.window_end)
    if activity.scope == "spacecraft":
        due = max(due, contact.aos)
    return due


def _start_next(ctx: Ctx, contact: ContactExecution) -> bool:
    """Start or settle the next thing in the three phases (CONOPS §4.3): AOS-phase template
    activities in order, then dynamic activities inside the window, then LOS-phase template
    activities. True if something changed and the next can be tried."""
    pending = [a for a in contact.activities if not a.complete]
    first_aos = next((a for a in pending if a.phase == "aos"), None)
    if first_aos is not None:
        return _try_template(ctx, contact, first_aos)
    if contact.in_window(ctx.now) and _try_dynamic(ctx, contact):
        return True
    first_los = next((a for a in pending if a.phase == "los"), None)
    if first_los is not None:
        return _try_template(ctx, contact, first_los)
    return False


# ---------------------------------------------------------------- pre-start checks


@dataclass(frozen=True)
class Refusal:
    """Why something can't start: a reason code (design.md §4.9) and a text (the reason in
    events and the API)."""

    code: str
    text: str


@dataclass(frozen=True)
class _Start:
    scope: str
    expected_duration_s: float
    bound: datetime
    constraints: list[str]
    hazardous: bool
    approval: str | None = None
    expired: bool = False


def _checks(  # noqa: PLR0911 - one return per check, in order
    ctx: Ctx, contact: ContactExecution, start: _Start, *, own_execution: str | None = None
) -> Refusal | _Wait | None:
    """The pre-start checks (design.md §4.4): ``None`` to start, a :class:`Refusal`, or
    :data:`WAIT` while another execution commands the spacecraft (``own_execution``, a
    retried task's, doesn't count)."""
    sc = ctx.sc
    if start.expired:
        return Refusal(codes.EXPIRED_LOAD, "the day this spc-load covers has ended")
    if start.hazardous and start.approval != "granted":
        # One 409 code whether none came or it was denied (D-30); the reason says which.
        why = APPROVAL_DENIED if start.approval == "denied" else APPROVAL_MISSING
        return Refusal(codes.APPROVAL_MISSING, why)
    if not time_fit(ctx.now, start.expected_duration_s, start.bound):
        return Refusal(codes.DOES_NOT_FIT, NO_LONGER_FITS)
    if not in_scope(start.scope, contact, ctx.now):
        return Refusal(codes.OUTSIDE_SCOPE, f"outside its scope window ({start.scope})")
    if (
        start.scope == "spacecraft"
        and sc.commanding != "free"
        and sc.commanding_execution_id != own_execution
    ):
        return WAIT
    failed = check_constraints(start.constraints, sc.telemetry, ctx.now)
    if failed is not None:
        return Refusal(codes.CONSTRAINT_FALSE, failed)
    return None


def approved(start: _Start) -> bool:
    """The model's guard ``approved``: not hazardous, or granted for this contact."""
    return not start.hazardous or start.approval == "granted"


def activity_guards(
    ctx: Ctx, contact: ContactExecution, is_approved: bool, checks_pass: bool
) -> dict[str, bool]:
    """The guards of ``TemplateActivityStates`` and ``DynamicActivityStates`` (#30):
    ``spacecraftOperating``, ``contactAutomated``, ``listAutomated``, ``approved`` and
    ``checksPass``. The checks test the approval first, so ``checksPass`` is false whenever
    ``approved`` is; the guards give the same answer either way."""
    return {
        "spacecraftOperating": not ctx.sc.paused,
        "contactAutomated": not contact.held,
        "listAutomated": ctx.sc.dynamic_list_mode == "automated",
        "approved": is_approved,
        "checksPass": checks_pass,
    }


def template_start(activity: Activity) -> _Start:
    return _Start(
        activity.scope,
        activity.expected_duration_s,
        activity.bound,
        activity.constraints,
        activity.hazardous,
        activity.approval,
    )


def dynamic_start(
    ctx: Ctx, contact: ContactExecution, activity: DynamicActivity, procedure: Procedure
) -> _Start:
    assert contact.window_end is not None
    return _Start(
        procedure.scope,
        procedure.expected_duration_s,
        contact.window_end,
        procedure.constraints,
        procedure.hazardous,
        dynamic_approval_of(contact, activity.activity_id),
        activity.expired(ctx.now),
    )


def dynamic_approval_of(contact: ContactExecution, activity_id: str) -> str | None:
    """A dynamic activity's approval for this contact as the checks see it: ``granted``,
    ``denied``, or ``None`` (not requested, not answered, missed or lapsed) (BD-101)."""
    approval = contact.dynamic_approval(activity_id)
    if approval is None or approval.approval not in ("granted", "denied"):
        return None
    return approval.approval


def checks(
    ctx: Ctx, contact: ContactExecution, start: _Start, *, own_execution: str | None = None
) -> Refusal | None:
    """The pre-start checks for an operator's request: another contact's execution
    commanding the spacecraft is a refusal, not a wait (BD-90)."""
    outcome = _checks(ctx, contact, start, own_execution=own_execution)
    if isinstance(outcome, _Wait):
        return Refusal(
            codes.ANOTHER_CONTACT_COMMANDING,
            "another contact's task still commands the spacecraft",
        )
    return outcome


def retry_checks(ctx: Ctx, contact: ContactExecution, task: Task) -> Refusal | None:
    """The pre-start checks for a retry of ``task`` (BD-85): its own execution doesn't
    count as another one commanding; a granted approval still holds. A paused spacecraft
    starts no new execution, a retry included (REQ-040, D-36); a hold doesn't count."""
    if ctx.sc.paused:
        return Refusal(codes.PAUSED, f"spacecraft {ctx.sc.scid} is paused")
    procedure = ctx.catalog.procedure(task.procedure_id)
    if procedure is None:
        return Refusal(codes.ACTIVITY_INVALID, f"procedure {task.procedure_id} doesn't exist")
    if task.kind == "template":
        activity = contact.activity(task.activity_id)
        start = (
            template_start(activity)
            if activity is not None
            else _Start(
                procedure.scope,
                procedure.expected_duration_s,
                task.bound,
                procedure.constraints,
                procedure.hazardous,
            )
        )
    else:
        listed = ctx.sc.dynamic_activity(task.activity_id)
        start = _Start(
            procedure.scope,
            procedure.expected_duration_s,
            task.bound,
            procedure.constraints,
            procedure.hazardous,
            dynamic_approval_of(contact, task.activity_id),  # the grant holds (BD-85)
            listed.expired(ctx.now) if listed is not None else False,
        )
    return checks(ctx, contact, start, own_execution=task.current_execution_id)


def arguments_of(sc: Spacecraft, contact: ContactExecution, task: Task) -> dict[str, Any]:
    """The arguments a task's activity runs with."""
    if task.kind == "template":
        activity = contact.activity(task.activity_id)
        return dict(activity.arguments) if activity is not None else {}
    listed = sc.dynamic_activity(task.activity_id)
    return dict(listed.arguments) if listed is not None else {}


def _held_up(ctx: Ctx, contact: ContactExecution) -> None:
    """A start waits because another contact's execution commands the spacecraft (BD-90):
    ``contact-held-up``, once per contact execution."""
    sc = ctx.sc
    if contact.held_up_alerted or sc.commanding_execution_id is None:
        return
    found = locate(sc, sc.commanding_execution_id)
    if found is not None and found[0] is contact:
        return
    contact.held_up_alerted = True
    ctx.touch(contact)
    refs = {"contact_id": contact.contact_id, "execution_id": sc.commanding_execution_id}
    holder = f" of contact {found[0].contact_id}" if found is not None else ""
    traceparent = None
    if found is not None:
        refs["task_id"] = found[1].task_id
        traceparent = task_traceparent(ctx, found[0], found[1])  # the task it waits for
    _alert(
        ctx,
        "contact-held-up",
        f"Contact {contact.contact_id}: spacecraft tasks wait until execution "
        f"{sc.commanding_execution_id}{holder} finishes",
        refs,
        traceparent=traceparent,
    )


def _try_template(ctx: Ctx, contact: ContactExecution, activity: Activity) -> bool:
    if ctx.now < due_at(contact, activity):
        return False
    procedure = ctx.catalog.procedure(activity.procedure_id)
    outcome: Refusal | _Wait | None
    if activity.invalid or procedure is None:
        outcome = Refusal(
            codes.ACTIVITY_INVALID, f"procedure {activity.procedure_id} doesn't exist"
        )
    else:
        outcome = _checks(ctx, contact, template_start(activity))
    if isinstance(outcome, _Wait):
        _held_up(ctx, contact)
        return False
    ctx.touch(contact)
    guards = activity_guards(ctx, contact, approved(template_start(activity)), outcome is None)
    if outcome is not None:
        fired = m.TEMPLATE_ACTIVITY.fire(activity.state, "ActivityDue", **guards)
        activity.state = fired[1]
        activity.result, activity.reason = "cancelled", outcome.text
        _info(
            "Activity not started",
            actions.ACTIVITY_REFUSED,
            _labels(contact, activity_id=activity.activity_id),
            reason=outcome.text,
        )
        return True
    activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ActivityDue", **guards)[1]
    start_template(ctx, contact, activity)
    return True


def start_template(ctx: Ctx, contact: ContactExecution, activity: Activity) -> Task:
    """The task of a template activity that just entered ``executing``."""
    task = _start_task(
        ctx,
        contact,
        activity_id=activity.activity_id,
        kind="template",
        procedure_id=activity.procedure_id,
        arguments=activity.arguments,
        scope=activity.scope,
        bound=activity.bound,
    )
    activity.task_id = task.task_id
    return task


def _try_dynamic(ctx: Ctx, contact: ContactExecution) -> bool:
    """Select the first listed activity that passes its checks, skipping ahead past those
    that don't (REQ-035); each is selected at most once per contact (BD-77)."""
    sc = ctx.sc
    if sc.dynamic_list_mode != "automated" or contact.window_end is None:
        return False
    for activity in sc.dynamic:
        if activity.state != "listed" or activity.activity_id in contact.dynamic_tried:
            continue
        procedure = ctx.catalog.procedure(activity.procedure_id)
        if procedure is None:
            continue  # invalid: never started (REQ-005)
        outcome = _checks(ctx, contact, dynamic_start(ctx, contact, activity, procedure))
        if isinstance(outcome, _Wait):
            _held_up(ctx, contact)
            continue
        if outcome is not None:
            if contact.refusals.get(activity.activity_id) != outcome.text:
                contact.refusals[activity.activity_id] = outcome.text
                ctx.touch(contact)
                _info(
                    "Dynamic activity stays on the list",
                    actions.ACTIVITY_REFUSED,
                    _labels(contact, activity_id=activity.activity_id),
                    reason=outcome.text,
                )
            continue
        guards = activity_guards(ctx, contact, True, True)  # approved: the checks passed
        activity.state = m.DYNAMIC_ACTIVITY.fire(activity.state, "ActivitySelect", **guards)[1]
        start_dynamic(ctx, contact, activity, procedure)
        return True
    return False


def start_dynamic(
    ctx: Ctx, contact: ContactExecution, activity: DynamicActivity, procedure: Procedure
) -> Task:
    """The task of a dynamic activity that just entered ``executing``; it isn't selected
    again in this contact (BD-77)."""
    assert contact.window_end is not None
    contact.dynamic_tried.append(activity.activity_id)
    contact.refusals.pop(activity.activity_id, None)
    ctx.fx.dynamic_list = True
    return _start_task(
        ctx,
        contact,
        activity_id=activity.activity_id,
        kind="dynamic",
        procedure_id=activity.procedure_id,
        arguments=activity.arguments,
        scope=procedure.scope,
        bound=contact.window_end,
    )


def _start_task(
    ctx: Ctx,
    contact: ContactExecution,
    *,
    activity_id: str,
    kind: str,
    procedure_id: str,
    arguments: dict[str, Any],
    scope: str,
    bound: datetime,
) -> Task:
    """Create the task and its first execution, and publish task.execute (REQ-030)."""
    task = Task(
        task_id=ctx.new_id(),
        contact_execution_id=contact.contact_execution_id,
        activity_id=activity_id,
        kind=kind,
        scid=ctx.sc.scid,
        procedure_id=procedure_id,
        scope=scope,
        bound=bound,
        started_at=ctx.now,
        trace_id=ctx.new_trace_id(),
    )
    contact.tasks.append(task)
    _execute(ctx, contact, task, arguments)
    return task


def _execute(ctx: Ctx, contact: ContactExecution, task: Task, arguments: dict[str, Any]) -> None:
    """A new execution of ``task`` (the first, or a retry's, BD-56): publish task.execute."""
    sc, now = ctx.sc, ctx.now
    execution = Execution(
        execution_id=ctx.new_id(), task_id=task.task_id, requested_at=now, last_progress_at=now
    )
    task.current_execution_id = execution.execution_id
    task.executions.append(execution.execution_id)
    task.watch_since = now
    contact.executions[execution.execution_id] = execution
    ctx.touch(contact)
    ctx.emit(
        events.TASK_EXECUTE,
        TaskExecute(
            scid=sc.scid,
            task_id=task.task_id,
            execution_id=execution.execution_id,
            procedure_id=task.procedure_id,
            arguments=arguments,
            activity_id=task.activity_id,
            kind=task.kind,
            contact_execution_id=contact.contact_execution_id,
        ),
        task_traceparent(ctx, contact, task),
    )
    if task.scope == "spacecraft":
        sc.commanding = m.COMMANDING.fire(sc.commanding, "TaskExecute", scopeSpacecraft=True)[1]
        sc.commanding_execution_id = execution.execution_id
        ctx.fx.spacecraft = True
    _info(
        "Task started",
        actions.TASK_STARTED,
        _labels(
            contact,
            activity_id=task.activity_id,
            task_id=task.task_id,
            execution_id=execution.execution_id,
            procedure_id=task.procedure_id,
        ),
        kind=task.kind,
        execution=len(task.executions),
    )


def cancel_task(ctx: Ctx, contact: ContactExecution, task: Task, reason: str) -> bool:
    """``CancelCommand``: publish task.cancel; the task completes once command-control
    confirms (REQ-039). False if the task's state refuses it."""
    if _task_fire(contact, task, "CancelCommand") is None:
        return False
    task.cancel_reason = reason
    task.watch_since = ctx.now
    ctx.touch(contact)
    _publish_cancel(ctx, contact, task, reason)
    return True


_cancel = cancel_task


def publish_cancel(ctx: Ctx, contact: ContactExecution, task: Task, reason: str) -> None:
    ctx.emit(
        events.TASK_CANCEL,
        TaskCancel(
            scid=contact.scid,
            task_id=task.task_id,
            execution_id=task.current_execution_id,
            reason=reason[:500],
        ),
        task_traceparent(ctx, contact, task),
    )
    _info(
        "Task cancel sent",
        actions.TASK_CANCELLED,
        _labels(contact, task_id=task.task_id, execution_id=task.current_execution_id),
        reason=reason,
    )


_publish_cancel = publish_cancel


def _complete_task(
    ctx: Ctx, contact: ContactExecution, task: Task, reason: str, failed_step: int | None
) -> None:
    """The task reached ``complete``: publish task.complete and settle its activity."""
    result = m.leaf(task.state)
    task.result, task.reason, task.failed_step = result, reason, failed_step
    task.finished_at = ctx.now
    ctx.touch(contact)
    ctx.fx.forecast = True
    ctx.emit(
        events.TASK_COMPLETE,
        TaskComplete(
            **ref(contact),
            task_id=task.task_id,
            activity_id=task.activity_id,
            kind=task.kind,
            result=result,
            failed_step=failed_step,
            reason=reason[:500],
            executions=len(task.executions),
        ),
        task_traceparent(ctx, contact, task),
    )
    labels = _labels(contact, activity_id=task.activity_id, task_id=task.task_id)
    extra: dict[str, Any] = {
        "event.action": actions.TASK_COMPLETED,
        "event.outcome": "success" if result == "pass" else "failure",
        "labels": labels,
        "details": {"result": result, "executions": len(task.executions)},
    }
    if result != "pass":
        extra = _extra(actions.TASK_COMPLETED, labels, reason, {"result": result})
        extra["event.outcome"] = "failure"
    log.log(logging.INFO if result == "pass" else logging.WARNING, "Task completed", extra=extra)
    if result == "pass" and task.procedure_id == SPC_LOAD:
        _uploaded(ctx, contact, task)
    if task.kind == "template":
        activity = contact.activity(task.activity_id)
        if activity is not None and activity.state == "executing":
            fired = m.TEMPLATE_ACTIVITY.fire(activity.state, "TaskComplete", result=result)
            activity.state = fired[1]
            activity.result, activity.reason = result, reason
        return
    _settle_dynamic(ctx, contact, task, result)


def _settle_dynamic(ctx: Ctx, contact: ContactExecution, task: Task, result: str) -> None:
    sc = ctx.sc
    dynamic = sc.dynamic_activity(task.activity_id)
    if dynamic is None or dynamic.state != "executing":
        return
    transition, dynamic.state = m.DYNAMIC_ACTIVITY.fire(
        dynamic.state, "TaskComplete", result=result, removalRequested=dynamic.removal_requested
    )
    ctx.fx.dynamic_list = True
    if transition.name == "passed":
        ctx.emit(
            events.ACTIVITY_COMPLETE,
            ActivityComplete(
                scid=sc.scid,
                activity_id=dynamic.activity_id,
                procedure_id=dynamic.procedure_id,
                contact_id=contact.contact_id,
                task_id=task.task_id,
            ),
            task_traceparent(ctx, contact, task),
        )
        _info(
            "Dynamic activity complete",
            actions.ACTIVITY_COMPLETED,
            _labels(contact, activity_id=task.activity_id, task_id=task.task_id),
        )
    if dynamic.state == "removed":
        sc.dynamic.remove(dynamic)
        sc.removed.append(dynamic.activity_id)


def _stop(ctx: Ctx, contact: ContactExecution) -> None:
    """``contact.stop`` at LOS + 2 min: unfinished tasks complete as cancelled, planned
    activities are unresolved, and the contact is graded (REQ-036, REQ-047). Paused with no
    task run, it is skipped and its planned activities are cancelled "paused" (BD-42)."""
    ctx.touch(contact)
    ctx.fx.forecast = True
    ctx.emit(events.CONTACT_STOP, ContactStop(**ref(contact)))
    task = contact.open_task()
    if task is not None:
        if m.top(task.state) not in CANCEL_SENT and ctx.now >= task.bound:
            _cancel(ctx, contact, task, BOUND_REACHED)  # a ground task's bound is contact.stop
        reason = task.cancel_reason or CONTACT_STOPPED
        name = _task_fire(contact, task, "ContactStop")
        if name in ("stopStarting", "stopRunning"):
            task.cancel_reason = reason
            _publish_cancel(ctx, contact, task, reason)
        if name is not None:
            _complete_task(ctx, contact, task, reason, None)
    skipped = ctx.sc.paused and not contact.tasks
    for activity in contact.activities:
        if activity.state == "planned":
            activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ContactStop")[1]
            activity.result = "cancelled"
            activity.reason = PAUSED if skipped else "not started before contact.stop"
    _lapse_grants(contact)
    passed, why = grade(contact)
    if skipped:
        why = PAUSED
    contact.state = m.CONTACT.fire(
        contact.state, "ContactStop", pausedWithNoTaskRun=skipped, gradedPass=passed
    )[1]
    contact.held = False
    contact.result, contact.reason = m.leaf(contact.state), why
    ctx.emit(
        events.CONTACT_COMPLETE,
        ContactComplete(
            **ref(contact),
            result=contact.result,
            reason=why[:500],
            activities=[
                ActivityGrade(
                    activity_id=a.activity_id,
                    result=a.result or "cancelled",
                    reason=a.reason[:500] if a.reason else None,
                )
                for a in contact.activities
            ],
        ),
    )
    log.log(
        logging.INFO if contact.result != "fail" else logging.WARNING,
        "Contact complete",
        extra={
            "event.action": actions.CONTACT_COMPLETED,
            "event.outcome": "success" if contact.result != "fail" else "failure",
            "labels": _labels(contact),
            "details": {"result": contact.result, "reason": why},
        },
    )


# ================================================================ approvals (§4.5)


def _approvals_to_request(contact: ContactExecution) -> list[Activity]:
    return [
        a
        for a in contact.activities
        if a.hazardous and not a.invalid and a.state == "planned" and a.approval is None
    ]


def _request_approvals(ctx: Ctx, contact: ContactExecution) -> None:
    """``approval.request`` for each hazardous activity, 15 min before ``contact.start`` or
    at once if the contact is built later (REQ-023). A template activity's deadline is its
    earliest start; a dynamic activity's is the contact's ``contact.start`` (BD-101)."""
    for activity in _approvals_to_request(contact):
        activity.approval_id = ctx.new_id()
        activity.approval = "requested"
        ctx.touch(contact)
        _emit_request(
            ctx,
            contact,
            approval_id=activity.approval_id,
            activity_id=activity.activity_id,
            procedure_id=activity.procedure_id,
            deadline=activity.earliest_start,
        )
    _request_dynamic_approvals(ctx, contact)


def _request_dynamic_approvals(ctx: Ctx, contact: ContactExecution) -> None:
    """Once per contact, before its ``contact.start``: one request for each hazardous
    activity on the list then, valid and not expired; one listed later waits for the next
    contact (BD-101, D-26). A contact built after its ``contact.start`` requests none: its
    deadline has passed."""
    if contact.dynamic_approvals_requested:
        return
    contact.dynamic_approvals_requested = True
    ctx.touch(contact)
    if ctx.now >= contact.start_at:
        return
    for listed in ctx.sc.dynamic:
        procedure = ctx.catalog.procedure(listed.procedure_id)
        if (
            listed.state != "listed"
            or procedure is None
            or not procedure.hazardous
            or listed.expired(ctx.now)
        ):
            continue
        approval = DynamicApproval(ctx.new_id(), listed.activity_id, listed.procedure_id)
        contact.dynamic_approvals.append(approval)
        ctx.fx.forecast = True
        _emit_request(
            ctx,
            contact,
            approval_id=approval.approval_id,
            activity_id=listed.activity_id,
            procedure_id=listed.procedure_id,
            deadline=contact.start_at,
        )


def _emit_request(
    ctx: Ctx,
    contact: ContactExecution,
    *,
    approval_id: str,
    activity_id: str,
    procedure_id: str,
    deadline: datetime,
) -> None:
    ctx.emit(
        events.APPROVAL_REQUEST,
        ApprovalRequest(
            **ref(contact),
            approval_id=approval_id,
            activity_id=activity_id,
            procedure_id=procedure_id,
            deadline=deadline,
        ),
    )
    _info(
        "Approval requested",
        actions.APPROVAL_REQUESTED,
        _labels(contact, activity_id=activity_id),
        approval_id=approval_id,
    )


def _approval_deadlines(ctx: Ctx, contact: ContactExecution) -> None:
    """``ApprovalDeadline`` (REQ-023). A hazardous template activity not granted by its
    earliest start is cancelled, ``approval-missing`` with an alert; this holds while the
    contact is held or the spacecraft paused too (D-27). A dynamic approval still open at
    ``contact.start`` is missed: the alert, and the activity stays listed but isn't started
    in this contact (BD-101)."""
    for activity in contact.activities:
        if (
            not activity.hazardous
            or activity.state != "planned"
            or activity.approval == "granted"
            or ctx.now < activity.earliest_start
        ):
            continue
        activity.state = m.TEMPLATE_ACTIVITY.fire(activity.state, "ApprovalDeadline")[1]
        activity.result, activity.reason = "cancelled", APPROVAL_MISSING
        ctx.touch(contact)
        ctx.fx.forecast = True
        _info(
            "Activity not started",
            actions.ACTIVITY_REFUSED,
            _labels(contact, activity_id=activity.activity_id),
            reason=activity.reason,
        )
        _missing_alert(ctx, contact, activity.activity_id, activity.approval_id, "its start")
    if ctx.now < contact.start_at:
        return
    for approval in contact.dynamic_approvals:
        if approval.approval != "requested":
            continue
        approval.approval = "missing"
        ctx.touch(contact)
        ctx.fx.forecast = True
        _missing_alert(ctx, contact, approval.activity_id, approval.approval_id, "contact.start")


def _missing_alert(
    ctx: Ctx, contact: ContactExecution, activity_id: str, approval_id: str | None, when: str
) -> None:
    refs = {"contact_id": contact.contact_id, "activity_id": activity_id}
    if approval_id is not None:
        refs["approval_id"] = approval_id
    _alert(
        ctx,
        "approval-missing",
        f"Activity {activity_id} of contact {contact.contact_id} reached {when} without an "
        "approval",
        refs,
    )


def _lapse_grants(contact: ContactExecution) -> None:
    """At ``contact.stop`` a dynamic grant lapses if its activity didn't run in the contact;
    the next contact gets a new request (BD-101)."""
    for approval in contact.dynamic_approvals:
        if approval.approval == "granted" and approval.activity_id not in contact.dynamic_tried:
            approval.approval = "lapsed"
            _info(
                "Approval lapsed",
                actions.APPROVAL_LAPSED,
                _labels(contact, activity_id=approval.activity_id),
                approval_id=approval.approval_id,
            )


# ================================================================ daily loads (BD-36, BD-38)


def _uploaded(ctx: Ctx, contact: ContactExecution, task: Task) -> None:
    """An ``spc-load`` task passed: the load is uploaded, with its ``schedule_version`` and
    ``load_date`` (its arguments), replacing an earlier one (REQ-011, BD-107). Active is
    what the spacecraft reports."""
    arguments = arguments_of(ctx.sc, contact, task)
    try:
        version = int(arguments["schedule_version"])
    except (KeyError, TypeError, ValueError):
        _warn(
            "Uploaded load has no schedule version",
            actions.LOAD_UPLOADED,
            _labels(contact, activity_id=task.activity_id, task_id=task.task_id),
            "no-schedule-version",
        )
        return
    load_date = arguments.get("load_date")
    ctx.sc.uploaded_load = UploadedLoad(
        schedule_version=version,
        load_date=str(load_date) if load_date is not None else None,
        activity_id=task.activity_id,
        uploaded_at=ctx.now,
    )
    ctx.fx.spacecraft = True
    _info(
        "Load uploaded",
        actions.LOAD_UPLOADED,
        _labels(contact, activity_id=task.activity_id, task_id=task.task_id),
        schedule_version=version,
        load_date=ctx.sc.uploaded_load.load_date,
    )


def load_not_active(ctx: Ctx) -> None:
    """The latest state report, sampled more than 2 s (one frame) after the upload, shows
    an older ``schedule_version`` than the uploaded load: ``load-at-risk`` (critical), once
    per uploaded load, and no contact request (REQ-011, BD-107). A higher version is no
    alert; grading is unchanged."""
    sc = ctx.sc
    load = sc.uploaded_load
    if load is None or load.not_active_alerted:
        return
    reported = load.not_active(sc.telemetry)
    if reported is None:
        return
    load.not_active_alerted = True
    ctx.fx.spacecraft = True
    _alert(
        ctx,
        "load-at-risk",
        f"load {load.schedule_version} uploaded but spacecraft reports {reported}",
        {
            "activity_id": load.activity_id,
            "schedule_version": str(load.schedule_version),
            "reported_schedule_version": str(reported),
        },
        severity="critical",
    )


def loads_at_risk(ctx: Ctx) -> None:
    """An ``spc-load`` still listed with no contact left before the day it covers starts:
    one ``load-at-risk`` alert (critical) and one ``contact.request`` (REQ-012, REQ-045)."""
    sc = ctx.sc
    if sc.schedule_version is None:
        return  # no schedule yet: no way to tell
    for activity in sc.dynamic:
        day = activity.load_day
        if day is None or activity.at_risk_reported or activity.state != "listed":
            continue
        if ctx.now >= day:
            continue  # its day has started: a late load is still allowed (BD-54)
        if any(
            c.phase in ("scheduled", "active") and c.aos < day and (c.window_end or c.los) > ctx.now
            for c in sc.contacts.values()
        ):
            continue
        activity.at_risk_reported = True
        ctx.fx.dynamic_list = True
        reason = (
            f"spc-load {activity.activity_id} is listed and no contact is left before "
            f"{format_time(day)}"
        )
        _alert(
            ctx,
            "load-at-risk",
            reason,
            {"activity_id": activity.activity_id, "procedure_id": activity.procedure_id},
            severity="critical",
        )
        ctx.emit(
            events.CONTACT_REQUEST,
            ContactRequest(scid=sc.scid, reason=reason, window_start=ctx.now, window_end=day),
        )
        _info(
            "Contact requested",
            actions.CONTACT_REQUESTED,
            {"scid": sc.scid, "activity_id": activity.activity_id},
            window_end=format_time(day),
        )
