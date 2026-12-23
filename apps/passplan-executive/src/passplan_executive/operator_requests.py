"""Operator requests (design.md §2.3, §4.9): hold and resume a contact, start and cancel an
activity, answer a prompt, grant or deny an approval, and pause, resume or set the
DynamicListMode of a spacecraft.

Each is a pure function on a :class:`~passplan_executive.engine.Ctx`, applied under the
spacecraft's lock like any other change. It checks everything first and raises
:class:`Refused` (409) or :class:`NotFound` (404) before it changes anything, so a refused
request changes nothing (§4.9). An accepted one publishes one
``passplan.operator-action.record`` for the spacecraft (REQ-063).

An operator's start goes through the pre-start checks in any mode (held, manual) with this
precedence, the first that applies wins (§4.9 settled with the verifier):

1. the contact isn't active (``not-active``) or the activity can't be started
   (``not-startable``);
2. ``another-contact-commanding``: another contact's execution commands the spacecraft;
3. ``expired-load``;
4. ``paused``: the spacecraft's PassplanMode;
5. a task is open in the contact: ``cancel-pending`` if it is cancelling, else
   ``task-running`` (one task at a time, REQ-032);
6. ``activity-invalid``: its procedure doesn't exist;
7. ``outside-window``: a dynamic activity outside the dynamic window;
8. the pre-start checks (§4.4): ``approval-missing`` (no grant for this contact, or a
   deny: one code, D-30),
   ``does-not-fit``, ``outside-scope``, ``constraint-false``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from contracts import (
    ContactHoldNotice,
    ContactResumeNotice,
    OperatorActionRecord,
    events,
    format_time,
)
from service_kit import actions
from service_kit.logs import LABEL_KEYS

from passplan_executive import codes, engine
from passplan_executive import machines as m
from passplan_executive.domain import (
    APPROVAL_DENIED,
    CANCELLED_BY_OPERATOR,
    Activity,
    ContactExecution,
    DynamicActivity,
    DynamicApproval,
    Spacecraft,
    Task,
)
from passplan_executive.engine import Ctx

log = logging.getLogger(__name__)

OPS_LEAD = "ops-lead"
OPERATOR = "operator"
ROLES = (OPERATOR, OPS_LEAD)


@dataclass(frozen=True)
class Actor:
    """Who asks (``X-Demo-User``, ``X-Demo-Role``), why, and the selection it belongs to."""

    user: str
    role: str
    reason: str | None = None
    selection_id: str | None = None


class Refused(Exception):
    """409: a rule refuses the request. ``detail`` starts with the code (§4.9)."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(f"{code}: {text}")
        self.code = code
        self.text = text

    @property
    def detail(self) -> str:
        return f"{self.code}: {self.text}"


class NotFound(Exception):
    """404: the ID names nothing passplan-executive knows."""

    def __init__(self, kind: str, ident: str) -> None:
        super().__init__(f"No {kind} {ident}")
        self.kind = kind
        self.ident = ident


# ---------------------------------------------------------------- lookups


def find_contact(fleet: dict[str, Spacecraft], contact_id: str) -> Spacecraft | None:
    """The spacecraft of a contact."""
    return next((sc for sc in fleet.values() if sc.by_contact_id(contact_id)), None)


def find_prompt(fleet: dict[str, Spacecraft], prompt_id: str) -> Spacecraft | None:
    """The spacecraft whose task has (or had) this prompt."""
    for sc in fleet.values():
        if _task_of_prompt(sc, prompt_id) is not None:
            return sc
    return None


def find_approval(fleet: dict[str, Spacecraft], approval_id: str) -> Spacecraft | None:
    """The spacecraft of an approval."""
    for sc in fleet.values():
        if _activity_of_approval(sc, approval_id) is not None:
            return sc
    return None


def _contact(sc: Spacecraft, contact_id: str) -> ContactExecution:
    found = sc.by_contact_id(contact_id)
    if found is None:
        raise NotFound("contact", contact_id)
    return found


def _active(contact: ContactExecution) -> None:
    if contact.phase != "active":
        raise Refused(codes.NOT_ACTIVE, f"contact {contact.contact_id} is {contact.phase}")


def _task_of_prompt(sc: Spacecraft, prompt_id: str) -> tuple[ContactExecution, Task] | None:
    for contact in sc.contacts.values():
        for task in contact.tasks:
            if task.prompt_id == prompt_id:
                return contact, task
    return None


Approval = Activity | DynamicApproval
"""A template activity (its approval is on it) or a dynamic approval of one contact."""


def _activity_of_approval(
    sc: Spacecraft, approval_id: str
) -> tuple[ContactExecution, Approval] | None:
    for contact in sc.contacts.values():
        for activity in contact.activities:
            if activity.approval_id == approval_id:
                return contact, activity
        for approval in contact.dynamic_approvals:
            if approval.approval_id == approval_id:
                return contact, approval
    return None


# ---------------------------------------------------------------- the record


def _record(
    ctx: Ctx,
    actor: Actor,
    action: str,
    task: tuple[ContactExecution, Task] | None = None,
    /,
    **refs: Any,
) -> None:
    """One ``passplan.operator-action.record`` for the spacecraft (REQ-063). A record about a
    task carries the task's trace context (design.md §2.1)."""
    fields = {k: v for k, v in refs.items() if v is not None}
    traceparent = engine.task_traceparent(ctx, *task) if task is not None else None
    ctx.emit(
        events.OPERATOR_ACTION_RECORD,
        OperatorActionRecord(
            scid=ctx.sc.scid,
            action=action,
            actor=actor.user,
            role=actor.role,
            reason=actor.reason,
            selection_id=actor.selection_id,
            **fields,
        ),
        traceparent,
    )
    log.info(
        "Operator action",
        extra={
            "event.action": actions.OPERATOR_ACTION,
            "event.outcome": "success",
            "user.name": actor.user,
            "labels": {
                "scid": ctx.sc.scid,
                **{k: str(v) for k, v in fields.items() if k in LABEL_KEYS and v is not None},
            },
            "user.roles": [actor.role],
            "details": {
                "action": action,
                "reason": actor.reason,
                **{k: v for k, v in fields.items() if k not in LABEL_KEYS and v is not None},
            },
        },
    )


def _contact_refs(contact: ContactExecution) -> dict[str, str]:
    return {
        "contact_id": contact.contact_id,
        "contact_execution_id": contact.contact_execution_id,
    }


# ---------------------------------------------------------------- hold and resume


def hold(ctx: Ctx, contact_id: str, actor: Actor) -> ContactExecution:
    """Automation starts nothing more in the contact (BD-21, REQ-043); the bound cancel and
    ``contact.stop`` still apply, and the Operator may still start and cancel."""
    contact = _contact(ctx.sc, contact_id)
    _active(contact)
    if not m.CONTACT.can_fire(contact.state, "ContactHold"):
        raise Refused(codes.HELD, f"contact {contact_id} is already held")
    contact.state = m.CONTACT.fire(contact.state, "ContactHold")[1]
    contact.held = True
    ctx.touch(contact)
    ctx.fx.forecast = True
    ctx.emit(
        events.CONTACT_HOLD,
        ContactHoldNotice(**engine.ref(contact), actor=actor.user),
    )
    _record(ctx, actor, "contact.hold", **_contact_refs(contact))
    return contact


def resume(ctx: Ctx, contact_id: str, actor: Actor) -> ContactExecution:
    """Hand the contact back to automation (REQ-044): what is still due and fits starts,
    late."""
    contact = _contact(ctx.sc, contact_id)
    _active(contact)
    if not m.CONTACT.can_fire(contact.state, "ContactResume"):
        raise Refused(codes.NOT_HELD, f"contact {contact_id} isn't held")
    contact.state = m.CONTACT.fire(contact.state, "ContactResume")[1]
    contact.held = False
    ctx.touch(contact)
    ctx.fx.forecast = True
    ctx.emit(
        events.CONTACT_RESUME,
        ContactResumeNotice(**engine.ref(contact), actor=actor.user),
    )
    _record(ctx, actor, "contact.resume", **_contact_refs(contact))
    return contact


# ---------------------------------------------------------------- start and cancel


def start_activity(ctx: Ctx, contact_id: str, activity_id: str, actor: Actor) -> ContactExecution:
    """An operator's start of a planned template activity or a listed dynamic activity
    (``ActivityStartCommand``), in any mode (BD-21, REQ-038)."""
    sc = ctx.sc
    contact = _contact(sc, contact_id)
    template = contact.activity(activity_id)
    dynamic = sc.dynamic_activity(activity_id) if template is None else None
    if template is None and dynamic is None:
        raise NotFound("activity", activity_id)
    _active(contact)
    if template is not None and template.state != "planned":
        raise Refused(codes.NOT_STARTABLE, f"activity {activity_id} is {m.top(template.state)}")
    if dynamic is not None and dynamic.state != "listed":
        raise Refused(codes.NOT_STARTABLE, f"activity {activity_id} is {dynamic.state}")
    procedure_id = template.procedure_id if template is not None else _pid(dynamic)
    procedure = ctx.catalog.procedure(procedure_id)
    scope = (
        template.scope
        if template is not None
        else (procedure.scope if procedure is not None else "spacecraft")
    )
    _another_contact(ctx, contact, scope)
    if dynamic is not None and dynamic.expired(ctx.now):
        raise Refused(codes.EXPIRED_LOAD, "the day this spc-load covers has ended")
    if sc.paused:
        raise Refused(codes.PAUSED, f"spacecraft {sc.scid} is paused")
    _no_open_task(contact)
    if procedure is None or (template is not None and template.invalid):
        raise Refused(codes.ACTIVITY_INVALID, f"procedure {procedure_id} doesn't exist")
    if template is not None:
        start = engine.template_start(template)
    else:
        assert dynamic is not None
        if not contact.in_window(ctx.now):
            raise Refused(codes.OUTSIDE_WINDOW, "outside the contact's dynamic window")
        start = engine.dynamic_start(ctx, contact, dynamic, procedure)
    refusal = engine.checks(ctx, contact, start)
    if refusal is not None:
        raise Refused(refusal.code, refusal.text)
    # Every refusal is raised above, so the guards hold: operating, approved, checks pass.
    guards = engine.activity_guards(ctx, contact, engine.approved(start), True)
    if template is not None:
        fired = m.TEMPLATE_ACTIVITY.fire(template.state, "ActivityStartCommand", **guards)
        template.state = fired[1]
        engine.start_template(ctx, contact, template)
    else:
        assert dynamic is not None
        fired = m.DYNAMIC_ACTIVITY.fire(dynamic.state, "ActivityStartCommand", **guards)
        dynamic.state = fired[1]
        engine.start_dynamic(ctx, contact, dynamic, procedure)
    ctx.touch(contact)
    started = contact.task_of_activity(activity_id)
    _record(
        ctx,
        actor,
        "activity.start",
        (contact, started) if started is not None else None,
        activity_id=activity_id,
        task_id=started.task_id if started is not None else None,
        **_contact_refs(contact),
    )
    return contact


def _pid(dynamic: DynamicActivity | None) -> str:
    assert dynamic is not None
    return dynamic.procedure_id


def _another_contact(ctx: Ctx, contact: ContactExecution, scope: str) -> None:
    """Another contact's execution still commands the spacecraft (BD-90, REQ-028)."""
    sc = ctx.sc
    if scope != "spacecraft" or sc.commanding == "free" or sc.commanding_execution_id is None:
        return
    holder = engine.locate(sc, sc.commanding_execution_id)
    if holder is not None and holder[0] is contact:
        return  # this contact's own task: one task at a time decides
    raise Refused(
        codes.ANOTHER_CONTACT_COMMANDING,
        f"execution {sc.commanding_execution_id} of another contact still commands "
        f"spacecraft {sc.scid}",
    )


def _no_open_task(contact: ContactExecution) -> None:
    task = contact.open_task()
    if task is None:
        return
    if m.top(task.state) == "cancelling":
        raise Refused(codes.CANCEL_PENDING, f"task {task.task_id} is waiting for its cancel")
    raise Refused(codes.TASK_RUNNING, f"task {task.task_id} ({task.activity_id}) is open")


def cancel_activity(ctx: Ctx, contact_id: str, activity_id: str, actor: Actor) -> ContactExecution:
    """Cancel the activity's open task (task.cancel, REQ-039), or a planned template
    activity before it starts (``operatorCancel``)."""
    sc = ctx.sc
    contact = _contact(sc, contact_id)
    template = contact.activity(activity_id)
    task = contact.task_of_activity(activity_id)
    if template is None and task is None and sc.dynamic_activity(activity_id) is None:
        raise NotFound("activity", activity_id)
    _active(contact)
    reason = _cancel_reason(actor)
    if task is not None and not task.complete:
        if m.top(task.state) == "cancelling":
            raise Refused(codes.CANCEL_PENDING, f"task {task.task_id} is already cancelling")
        if not m.TASK.can_fire(task.state, "CancelCommand"):
            raise Refused(codes.NOT_RUNNING, f"task {task.task_id} can't be cancelled")
        engine.cancel_task(ctx, contact, task, reason)
        _record(
            ctx,
            actor,
            "activity.cancel",
            (contact, task),
            activity_id=activity_id,
            task_id=task.task_id,
            **_contact_refs(contact),
        )
        return contact
    if template is not None and template.state == "planned":
        template.state = m.TEMPLATE_ACTIVITY.fire(template.state, "CancelCommand")[1]
        template.result, template.reason = "cancelled", reason
        ctx.touch(contact)
        ctx.fx.forecast = True
        _record(ctx, actor, "activity.cancel", activity_id=activity_id, **_contact_refs(contact))
        return contact
    raise Refused(codes.NOT_RUNNING, f"activity {activity_id} has no task to cancel")


def _cancel_reason(actor: Actor) -> str:
    text = f"{CANCELLED_BY_OPERATOR} {actor.user}"
    return f"{text}: {actor.reason}"[:500] if actor.reason else text


# ---------------------------------------------------------------- prompts


def respond(ctx: Ctx, prompt_id: str, response: str, actor: Actor) -> ContactExecution:
    """Answer a prompt (BD-56): ``retry`` cancels the execution and, once it has finished,
    starts a new execution of the same task if the pre-start checks still pass (BD-85);
    ``cancel`` cancels the task."""
    found = _task_of_prompt(ctx.sc, prompt_id)
    if found is None:
        raise NotFound("prompt", prompt_id)
    contact, task = found
    if not task.prompt_open:
        raise Refused(codes.PROMPT_CLOSED, f"prompt {prompt_id} is no longer open")
    refs = {
        "prompt_id": prompt_id,
        "task_id": task.task_id,
        "activity_id": task.activity_id,
        **_contact_refs(contact),
    }
    if response == "cancel":
        task.state = m.TASK.fire(task.state, "PromptRespond", choice="cancel")[1]
        task.cancel_reason = _cancel_reason(actor)
    else:
        refusal = engine.retry_checks(ctx, contact, task)
        if refusal is not None:
            raise Refused(refusal.code, refusal.text)
        fired = m.TASK.fire(task.state, "PromptRespond", choice="retry", retryChecksPass=True)
        task.state = fired[1]
        task.cancel_reason = f"retry by {actor.user}"
    task.watch_since = ctx.now
    ctx.touch(contact)
    engine.publish_cancel(ctx, contact, task, task.cancel_reason)
    _record(ctx, actor, "prompt.respond", (contact, task), response=response, **refs)
    return contact


# ---------------------------------------------------------------- approvals


def grant(ctx: Ctx, approval_id: str, actor: Actor) -> ContactExecution:
    """The Ops Lead grants a hazardous activity's approval (REQ-023); a dynamic activity's
    grant covers this contact only (BD-101)."""
    contact, target = _open_approval(ctx, approval_id)
    target.approval = "granted"
    return _decided(
        ctx, actor, "approval.grant", approval_id=approval_id, contact=contact, target=target
    )


def deny(ctx: Ctx, approval_id: str, actor: Actor) -> ContactExecution:
    """The Ops Lead denies it (§4.5): a template activity is cancelled at once,
    ``approval-denied`` (``approvalDenied``, also while held or paused, D-27); a dynamic one
    stays listed but isn't started in this contact, and no alert is raised (BD-101)."""
    contact, target = _open_approval(ctx, approval_id)
    target.approval = "denied"
    if isinstance(target, Activity):
        fired = m.TEMPLATE_ACTIVITY.fire(target.state, "ApprovalDecision", granted=False)
        target.state = fired[1]
        target.result, target.reason = "cancelled", APPROVAL_DENIED
    return _decided(
        ctx, actor, "approval.deny", approval_id=approval_id, contact=contact, target=target
    )


def _decided(
    ctx: Ctx,
    actor: Actor,
    action: str,
    *,
    approval_id: str,
    contact: ContactExecution,
    target: Approval,
) -> ContactExecution:
    ctx.touch(contact)
    ctx.fx.forecast = True
    _record(
        ctx,
        actor,
        action,
        approval_id=approval_id,
        activity_id=target.activity_id,
        **_contact_refs(contact),
    )
    return contact


def _open_approval(ctx: Ctx, approval_id: str) -> tuple[ContactExecution, Approval]:
    """The approval, if it can still be decided: requested and before its deadline (a
    template activity's earliest start, a dynamic one's ``contact.start``); else 409
    ``approval-closed`` (§4.5, BD-101)."""
    found = _activity_of_approval(ctx.sc, approval_id)
    if found is None:
        raise NotFound("approval", approval_id)
    contact, target = found
    if isinstance(target, Activity):
        deadline, what = target.earliest_start, f"activity is {m.top(target.state)}"
        is_open = target.approval == "requested" and target.state == "planned"
    else:
        deadline, what = contact.start_at, f"contact is {contact.phase}"
        is_open = target.approval == "requested" and contact.phase == "scheduled"
    if not is_open or ctx.now >= deadline:
        raise Refused(
            codes.APPROVAL_CLOSED,
            f"approval {approval_id} is {target.approval}; {what}; deadline "
            f"{format_time(deadline)}",
        )
    return contact, target


# ---------------------------------------------------------------- selections


def pause(ctx: Ctx, actor: Actor) -> Spacecraft:
    """PassplanMode ``paused``: no task starts (BD-44, REQ-040); running tasks go on."""
    sc = ctx.sc
    if m.PASSPLAN_MODE.can_fire(sc.passplan_mode, "PassplanPause"):
        sc.passplan_mode = m.PASSPLAN_MODE.fire(sc.passplan_mode, "PassplanPause")[1]
        ctx.fx.spacecraft = True
        ctx.fx.forecast = True
    _record(ctx, actor, "passplan.pause")
    return sc


def unpause(ctx: Ctx, actor: Actor) -> Spacecraft:
    """PassplanMode ``operating`` (REQ-041): what is still due and fits starts, late."""
    sc = ctx.sc
    if m.PASSPLAN_MODE.can_fire(sc.passplan_mode, "PassplanResume"):
        sc.passplan_mode = m.PASSPLAN_MODE.fire(sc.passplan_mode, "PassplanResume")[1]
        ctx.fx.spacecraft = True
        ctx.fx.forecast = True
    _record(ctx, actor, "passplan.resume")
    return sc


def set_mode(ctx: Ctx, mode: str, actor: Actor) -> Spacecraft:
    """DynamicListMode (REQ-038): in ``manual`` automation selects no dynamic activity."""
    sc = ctx.sc
    manual = mode == "manual"
    if m.DYNAMIC_LIST_MODE.can_fire(sc.dynamic_list_mode, "DynamicListModeSet", manual=manual):
        sc.dynamic_list_mode = m.DYNAMIC_LIST_MODE.fire(
            sc.dynamic_list_mode, "DynamicListModeSet", manual=manual
        )[1]
        ctx.fx.spacecraft = True
        ctx.fx.forecast = True
    _record(ctx, actor, "dynamic-list-mode.set", mode=mode)
    return sc


def refused(actor: Actor, action: str, error: Refused, scid: str | None) -> None:
    """A refused request is logged only (§4.9)."""
    log.info(
        "Operator request refused",
        extra={
            "event.action": actions.OPERATOR_REFUSED,
            "event.outcome": "failure",
            "event.reason": error.code,
            "user.name": actor.user,
            "labels": {"scid": scid} if scid else {},
            "user.roles": [actor.role],
            "details": {"action": action, "text": error.text},
        },
    )
