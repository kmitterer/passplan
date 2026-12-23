"""passplan-executive's read routes (design.md §2.3, §4.8) and the TC-45 fault hook."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from contracts import Arguments, ForecastUpdate
from contracts.fields import CONTACT_ID_PATTERN, ID_PATTERN, Timestamp
from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field
from service_kit import actions
from service_kit.bodies import RequestBody
from service_kit.outbox import OutboxRelay
from service_kit.problem import Problem, ProblemError

from passplan_executive import machines as m
from passplan_executive.domain import ContactExecution, Spacecraft, Task
from passplan_executive.forecaster import Forecaster
from passplan_executive.service import Executive

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1")
faults_router = APIRouter(prefix="/v1")

NOT_READY: dict[int | str, dict[str, Any]] = {
    503: {"model": Problem, "description": "State not loaded yet"}
}
ContactState = Literal["scheduled", "active", "complete", "rejected", "cancelled"]


class Window(BaseModel):
    start: Timestamp
    end: Timestamp


class ContactItem(BaseModel):
    """One contact execution; fields without a value are left out."""

    scid: str
    contact_id: str
    contact_execution_id: str
    contact_type: str
    antenna: str
    aos: Timestamp
    los: Timestamp
    start_at: Timestamp
    stop_at: Timestamp
    state: ContactState
    """The model's state (ContactExecutionStates), plus ``rejected`` and ``cancelled``."""
    result: Literal["pass", "fail", "skipped"] | None = None
    reason: str | None = None
    cancelled_at: Timestamp | None = None
    schedule_version: int


class ContactList(BaseModel):
    contacts: list[ContactItem]


class ActivityView(BaseModel):
    """A template activity, or a dynamic activity that ran in this contact or has an
    approval for it (BD-101)."""

    activity_id: str
    kind: Literal["template", "dynamic"]
    procedure_id: str
    arguments: Arguments
    earliest_start: Timestamp | None = None
    expected_duration_s: float | None = None
    state: Literal["planned", "executing", "complete"]
    result: Literal["pass", "fail", "cancelled"] | None = None
    reason: str | None = None
    hazardous: bool = False
    approval_id: str | None = None
    """A hazardous activity's approval, once requested (REQ-023); a dynamic activity's is
    for this contact only (BD-101)."""
    approval: Literal["requested", "granted", "denied", "missing", "lapsed"] | None = None
    """``missing``: the deadline passed without a decision; ``lapsed``: a dynamic grant
    whose activity didn't run in this contact."""


class PromptView(BaseModel):
    """An open prompt: the task waits for an Operator's response (REQ-042)."""

    prompt_id: str
    text: str
    failed_step: int | None = None


class TaskView(BaseModel):
    task_id: str
    activity_id: str
    kind: Literal["template", "dynamic"]
    procedure_id: str
    state: Literal["starting", "running", "retrying", "cancelling", "complete"]
    """The model's TaskStates (top level)."""
    execution_id: str
    executions: list[str]
    step: int
    step_count: int | None = None
    result: Literal["pass", "fail", "cancelled"] | None = None
    failed_step: int | None = None
    reason: str | None = None
    bound: Timestamp
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None
    stalled: bool = False
    """The watchdog found no progress for 30 s (REQ-031); not a failure."""
    waiting_for: Literal["begin", "advance", "finish"] | None = None
    """What a stalled task waits for (BD-89); only while stalled."""
    stalled_since: Timestamp | None = None
    prompt: PromptView | None = None
    """The open prompt, while the task is prompting."""


class ContactDetail(ContactItem):
    held: bool = False
    dynamic_window: Window | None = None
    los_remaining_s: float | None = Field(
        default=None, description="Simulated seconds to LOS (active contacts only, REQ-051)"
    )
    activities: list[ActivityView]
    tasks: list[TaskView]
    refusals: dict[str, str] = Field(
        default_factory=dict,
        description="Why each dynamic activity didn't start in this contact (latest reason)",
    )


class UploadedLoadView(BaseModel):
    """The latest spc-load whose task passed (REQ-011, BD-107)."""

    schedule_version: int
    load_date: str | None = None
    activity_id: str
    uploaded_at: datetime = Field(description="Simulated time of the passing task.finish")


class SpacecraftView(BaseModel):
    scid: str
    passplan_mode: Literal["operating", "paused"]
    dynamic_list_mode: Literal["automated", "manual"]
    paused: bool
    schedule_version: int | None = Field(
        default=None,
        description="The active schedule_version: the one the spacecraft reports (REQ-011, "
        "BD-36), so a load counts only once it reached the spacecraft",
    )
    contact_schedule_version: int | None = Field(
        default=None, description="The latest contact schedule from Mission Planning"
    )
    uploaded_load: UploadedLoadView | None = Field(
        default=None,
        description="The latest spc-load uploaded (its task passed); absent before the first "
        "(REQ-011, BD-107). Active is schedule_version",
    )
    list_version: int | None = None
    commanding: str
    expired_loads: list[str] = Field(
        default_factory=list,
        description="Listed spc-load activities whose day has ended (REQ-027): never started",
    )


class SpacecraftList(BaseModel):
    spacecraft: list[SpacecraftView]


def _executive(request: Request) -> Executive:
    executive: Executive = request.app.state.executive
    if not executive.ready.is_set():
        raise ProblemError(503, "not-ready", "passplan-executive is still loading its state")
    return executive


def _now(request: Request) -> datetime | None:
    runtime = getattr(request.app.state, "runtime", None)
    return runtime.clock.try_now() if runtime is not None else None


def _item(c: ContactExecution) -> dict[str, Any]:
    return {
        "scid": c.scid,
        "contact_id": c.contact_id,
        "contact_execution_id": c.contact_execution_id,
        "contact_type": c.contact_type,
        "antenna": c.antenna,
        "aos": c.aos,
        "los": c.los,
        "start_at": c.start_at,
        "stop_at": c.stop_at,
        "state": c.phase,
        "result": c.result,
        "reason": c.reason,
        "cancelled_at": c.cancelled_at,
        "schedule_version": c.schedule_version,
    }


def _stall(task: Task) -> dict[str, Any]:
    if not task.stalled:
        return {}
    return {"stalled": True, "waiting_for": task.waiting_for, "stalled_since": task.watch_since}


def _prompt(task: Task) -> PromptView | None:
    if not task.prompt_open or task.prompt_id is None:
        return None
    return PromptView(
        prompt_id=task.prompt_id,
        text=task.prompt_text or "",
        failed_step=task.prompt_failed_step,
    )


def _detail(
    c: ContactExecution, sc: Spacecraft, executive: Executive, now: datetime | None
) -> ContactDetail:
    activities: list[ActivityView] = [
        ActivityView(
            activity_id=a.activity_id,
            kind="template",
            procedure_id=a.procedure_id,
            arguments=a.arguments,
            earliest_start=a.earliest_start,
            expected_duration_s=a.expected_duration_s,
            state=m.top(a.state),
            result=a.result,
            reason=a.reason,
            hazardous=a.hazardous,
            approval_id=a.approval_id,
            approval=a.approval,
        )
        for a in c.activities
    ]
    ran: set[str] = set()
    for task in c.tasks:
        if task.kind != "dynamic":
            continue
        ran.add(task.activity_id)
        listed = sc.dynamic_activity(task.activity_id)
        procedure = executive.catalog.procedures.get(task.procedure_id)
        approval = c.dynamic_approval(task.activity_id)
        activities.append(
            ActivityView(
                activity_id=task.activity_id,
                kind="dynamic",
                procedure_id=task.procedure_id,
                arguments=listed.arguments if listed else {},
                expected_duration_s=procedure.expected_duration_s if procedure else None,
                state="complete" if task.complete else "executing",
                result=task.result,
                reason=task.reason,
                hazardous=approval is not None,
                approval_id=approval.approval_id if approval else None,
                approval=approval.approval if approval else None,
            )
        )
    for approval in c.dynamic_approvals:
        if approval.activity_id in ran:
            continue
        listed = sc.dynamic_activity(approval.activity_id)
        procedure = executive.catalog.procedures.get(approval.procedure_id)
        activities.append(
            ActivityView(
                activity_id=approval.activity_id,
                kind="dynamic",
                procedure_id=approval.procedure_id,
                arguments=listed.arguments if listed else {},
                expected_duration_s=procedure.expected_duration_s if procedure else None,
                state="planned",
                reason=c.refusals.get(approval.activity_id),
                hazardous=True,
                approval_id=approval.approval_id,
                approval=approval.approval,
            )
        )
    tasks = []
    for task in c.tasks:
        execution = c.executions.get(task.current_execution_id)
        tasks.append(
            TaskView(
                task_id=task.task_id,
                activity_id=task.activity_id,
                kind=task.kind,
                procedure_id=task.procedure_id,
                state=m.top(task.state),
                execution_id=task.current_execution_id,
                executions=list(task.executions),
                step=execution.step if execution else 0,
                step_count=execution.step_count if execution else None,
                result=task.result,
                failed_step=task.failed_step,
                reason=task.reason,
                bound=task.bound,
                started_at=task.started_at,
                finished_at=task.finished_at,
                prompt=_prompt(task),
                **_stall(task),
            )
        )
    window = (
        Window(start=c.window_start, end=c.window_end)
        if c.window_start is not None and c.window_end is not None
        else None
    )
    remaining = None
    if c.phase == "active" and now is not None:
        remaining = max((c.los - now).total_seconds(), 0.0)
    return ContactDetail(
        **_item(c),
        held=c.held,
        dynamic_window=window,
        los_remaining_s=remaining,
        activities=activities,
        tasks=tasks,
        refusals=dict(c.refusals),
    )


VIEWS: dict[str, tuple[str, ...]] = {
    "active": ("active",),
    "upcoming": ("scheduled",),
    "history": ("complete",),
}


@router.get(
    "/contacts",
    response_model=ContactList,
    response_model_exclude_none=True,
    responses=NOT_READY,
    summary="Contact executions: active, upcoming (scheduled) or history (complete)",
    tags=["contacts"],
)
async def list_contacts(
    request: Request,
    view: Annotated[
        Literal["active", "upcoming", "history"] | None,
        Query(description="Leave out for every contact execution, rejected and cancelled too"),
    ] = None,
    scid: Annotated[str | None, Query(pattern=ID_PATTERN)] = None,
    from_: Annotated[
        datetime | None, Query(alias="from", description="AOS at or after (simulated)")
    ] = None,
    to: Annotated[datetime | None, Query(description="AOS before (simulated)")] = None,
) -> dict[str, Any]:
    executive = _executive(request)
    phases = VIEWS.get(view) if view else None
    fleet = [executive.fleet[scid]] if scid in executive.fleet else []
    if scid is None:
        fleet = list(executive.fleet.values())
    found = [
        c
        for sc in fleet
        for c in sc.contacts.values()
        if (phases is None or c.phase in phases)
        and (from_ is None or c.aos >= from_)
        and (to is None or c.aos < to)
    ]
    newest_first = view == "history"
    found.sort(key=lambda c: (c.aos, c.scid, c.contact_id), reverse=newest_first)
    return {"contacts": [_item(c) for c in found]}


@router.get(
    "/contacts/{contact_id}",
    response_model=ContactDetail,
    response_model_exclude_none=True,
    responses={404: {"model": Problem, "description": "Unknown contact"}, **NOT_READY},
    summary="One contact execution with its activities and tasks",
    tags=["contacts"],
)
async def get_contact(
    request: Request,
    contact_id: Annotated[str, Path(pattern=CONTACT_ID_PATTERN)],
) -> ContactDetail:
    executive = _executive(request)
    for sc in executive.fleet.values():
        contact = sc.by_contact_id(contact_id)
        if contact is not None:
            return _detail(contact, sc, executive, _now(request))
    raise ProblemError(404, "contact-not-found", f"No contact {contact_id}")


@router.get(
    "/spacecraft",
    response_model=SpacecraftList,
    response_model_exclude_none=True,
    responses=NOT_READY,
    summary="Every spacecraft's modes and active schedule version",
    tags=["spacecraft"],
)
async def list_spacecraft(request: Request) -> SpacecraftList:
    executive = _executive(request)
    now = _now(request)
    return SpacecraftList(
        spacecraft=[
            spacecraft_view(sc, now)
            for sc in sorted(executive.fleet.values(), key=lambda s: s.scid)
        ]
    )


def active_schedule_version(sc: Spacecraft) -> int | None:
    """The schedule_version in the spacecraft's latest state report (REQ-011, BD-36)."""
    if sc.telemetry is None:
        return None
    value = sc.telemetry.values.get("schedule_version")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def spacecraft_view(sc: Spacecraft, now: datetime | None) -> SpacecraftView:
    return SpacecraftView(
        scid=sc.scid,
        passplan_mode=sc.passplan_mode,
        dynamic_list_mode=sc.dynamic_list_mode,
        paused=sc.paused,
        schedule_version=active_schedule_version(sc),
        contact_schedule_version=sc.schedule_version,
        uploaded_load=(
            UploadedLoadView(
                schedule_version=sc.uploaded_load.schedule_version,
                load_date=sc.uploaded_load.load_date,
                activity_id=sc.uploaded_load.activity_id,
                uploaded_at=sc.uploaded_load.uploaded_at,
            )
            if sc.uploaded_load is not None
            else None
        ),
        list_version=sc.list_version,
        commanding=sc.commanding,
        expired_loads=[
            a.activity_id
            for a in sc.dynamic
            if now is not None and a.state == "listed" and a.expired(now)
        ],
    )


@router.get(
    "/spacecraft/{scid}/forecast",
    response_model=ForecastUpdate,
    response_model_exclude_none=True,
    responses={404: {"model": Problem, "description": "Unknown spacecraft"}, **NOT_READY},
    summary="The spacecraft's latest forecast: a prediction, never a result (REQ-055)",
    tags=["spacecraft"],
)
async def get_forecast(
    request: Request,
    scid: Annotated[str, Path(pattern=ID_PATTERN)],
) -> ForecastUpdate:
    _executive(request)
    forecaster: Forecaster = request.app.state.forecaster
    found = forecaster.current(scid)
    if found is None:
        raise ProblemError(404, "spacecraft-not-found", f"No spacecraft {scid}")
    return found


class Fault(RequestBody):
    """A fault for TC-45: ``hold-outbox`` or ``release-outbox``."""

    kind: Annotated[str, Field(min_length=1, max_length=64)]


class FaultResult(BaseModel):
    kind: str
    outbox_held: bool


@faults_router.post(
    "/faults",
    response_model=FaultResult,
    responses={422: {"model": Problem, "description": "Another kind"}},
    summary="Hold or release the outbox relay (only with FAULTS_ENABLED=true)",
    tags=["faults"],
)
async def inject_fault(request: Request, fault: Fault) -> FaultResult:
    relay: OutboxRelay = request.app.state.relay
    if fault.kind == "hold-outbox":
        relay.hold()
        action = actions.OUTBOX_HELD
    elif fault.kind == "release-outbox":
        relay.release()
        action = actions.OUTBOX_RELEASED
    else:
        raise ProblemError(
            422, "fault-kind-unsupported", "Only hold-outbox and release-outbox are supported"
        )
    log.warning(
        "Fault injected",
        extra={
            "event.action": actions.FAULT_INJECTED,
            "event.outcome": "success",
            "details": {"kind": fault.kind, "effect": action},
        },
    )
    return FaultResult(kind=fault.kind, outbox_held=relay.held)
