"""passplan-executive's domain: contact executions, activities, tasks and executions, the
catalog copy, telemetry and the pre-start checks (design.md §4.2 to §4.4).

Pure: no I/O, ``now`` (simulated) is passed in. State names are the leaf paths of the
model's state machines (:mod:`passplan_executive.machines`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from contracts import ProcedureUpdate, TemplateUpdate, TimeRef, format_time, parse_time
from contracts.constraints import ConstraintError, holds, parse_constraint

from passplan_executive import machines as m

START_LEAD = timedelta(minutes=2)
"""``contact.start`` is AOS - 2 min and ``contact.stop`` LOS + 2 min (BD-11)."""
FIT_MARGIN_S = 5.0
"""Time fit margin (REQ-022)."""
STALE_AFTER_S = 10.0
"""A telemetry value older than this (simulated) makes its constraint false (REQ-021)."""
WATCHDOG_S = 30.0
"""The watchdog interval, simulated (REQ-031, BD-43)."""
APPROVAL_LEAD = timedelta(minutes=15)
"""``approval.request`` goes this long (simulated) before ``contact.start`` (REQ-023)."""
SPC_LOAD = "spc-load"
"""The procedure of the daily load (BD-36)."""
KEEP_COMPLETE = timedelta(days=7)
"""Completed (also rejected and cancelled) contact executions are deleted this long
(simulated) after their ``contact.stop`` (REQ-052)."""
WATCHED: dict[str, str] = {
    "starting.waiting": "begin",
    "running.executing": "advance",
    "retrying.waiting": "finish",
    "cancelling.waiting": "finish",
}
"""Task states the watchdog watches, and what each waits for (BD-89). A prompting task waits
for an Operator, not command-control: it is never stalled (TC-29)."""

# Reasons (task.complete, contact.complete and the API).
NO_LONGER_FITS = "no longer fits"
BOUND_REACHED = "bound reached"
CONTACT_STOPPED = "contact stopped"
APPROVAL_MISSING = "approval-missing"
APPROVAL_DENIED = "approval-denied"
PAUSED = "paused"
CANCELLED_BY_OPERATOR = "cancelled by operator"
SCHEDULE_REPLACED = "schedule-replaced"

_CODE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_REASON_CODES = (
    (NO_LONGER_FITS, "no-longer-fits"),
    (BOUND_REACHED, "bound-reached"),
    (CONTACT_STOPPED, "contact-stopped"),
    ("constraint ", "constraint-false"),
    ("command not verified", "not-verified"),
    ("condition not met", "condition-not-met"),
    ("script error", "script-error"),
    ("not started before contact.stop", "not-started"),
    ("injected failure", "step-failed"),
    (CANCELLED_BY_OPERATOR, "cancelled-by-operator"),
    ("retry by ", "retry-by-operator"),
    ("retry refused", "retry-refused"),
)


def reason_code(reason: str | None) -> str | None:
    """The short code logged as ``event.reason`` for a free-text reason (logging.md §2):
    the reason itself if it is a code already, a known code, or the reason's first words."""
    if not reason:
        return None
    if _CODE.fullmatch(reason):
        return reason
    for prefix, code in _REASON_CODES:
        if reason.startswith(prefix):
            return code
    words = re.findall(r"[a-z]+", reason.split(":", 1)[0].lower())[:4]
    return "-".join(words) or "other"


# ---------------------------------------------------------------- catalog copy


@dataclass
class Procedure:
    procedure_id: str
    version: int
    scope: str
    constraints: list[str]
    expected_duration_s: float
    hazardous: bool
    retired: bool = False

    @classmethod
    def from_update(cls, update: ProcedureUpdate) -> Procedure:
        return cls(
            procedure_id=update.procedure_id,
            version=update.version,
            scope=update.scope,
            constraints=list(update.constraints),
            expected_duration_s=update.expected_duration_s,
            hazardous=update.hazardous,
        )


@dataclass
class Template:
    contact_type: str
    version: int
    document: TemplateUpdate
    retired: bool = False


@dataclass
class Catalog:
    """The procedures and templates passplan-administrator published."""

    procedures: dict[str, Procedure] = field(default_factory=dict)
    templates: dict[str, Template] = field(default_factory=dict)

    def procedure(self, procedure_id: str) -> Procedure | None:
        """A procedure that exists and isn't retired."""
        found = self.procedures.get(procedure_id)
        return None if found is None or found.retired else found

    def template(self, contact_type: str) -> Template | None:
        found = self.templates.get(contact_type)
        return None if found is None or found.retired else found


# ---------------------------------------------------------------- telemetry


@dataclass
class Telemetry:
    """The latest spacecraft-state report of one spacecraft."""

    sampled_at: datetime
    values: dict[str, Any]


def check_constraints(
    constraints: list[str], telemetry: Telemetry | None, now: datetime
) -> str | None:
    """``None`` if every constraint holds, else the reason, naming the constraint and the
    value seen (REQ-021). A value whose report was sampled more than 10 s (simulated) before
    ``now`` counts as false, and so does a value never reported."""
    for text in constraints:
        try:
            constraint = parse_constraint(text)
        except ConstraintError:
            return f"constraint {text} not met: it doesn't parse"
        if telemetry is None or constraint.name not in telemetry.values:
            return f"constraint {text} not met: {constraint.name} not reported"
        value = telemetry.values[constraint.name]
        age = (now - telemetry.sampled_at).total_seconds()
        if age > STALE_AFTER_S:
            return (
                f"constraint {text} not met: {constraint.name} = {_show(value)} is "
                f"{age:.1f} s old (limit {STALE_AFTER_S:g} s)"
            )
        if not holds(constraint, value):
            return f"constraint {text} not met: {constraint.name} = {_show(value)}"
    return None


def _show(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f"'{value}'"
    return f"{value:g}" if isinstance(value, float) else str(value)


# ---------------------------------------------------------------- contact executions


@dataclass
class Execution:
    """One execution of a task (BD-56), mirrored from command-control's task events."""

    execution_id: str
    task_id: str
    state: str = m.TASK_EXECUTION.start
    step: int = 0
    step_count: int | None = None
    result: str | None = None
    message: str | None = None
    failed_step: int | None = None
    requested_at: datetime | None = None
    last_progress_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def finished(self) -> bool:
        return m.top(self.state) == "complete"


@dataclass
class Task:
    """The run of one activity in one contact execution (TaskStates)."""

    task_id: str
    contact_execution_id: str
    activity_id: str
    kind: str  # template or dynamic
    scid: str
    procedure_id: str
    scope: str
    bound: datetime
    state: str = m.TASK.start
    current_execution_id: str = ""
    executions: list[str] = field(default_factory=list)
    result: str | None = None
    failed_step: int | None = None
    reason: str | None = None
    cancel_reason: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    watch_since: datetime | None = None
    """When the wait the watchdog times began: task.execute, the latest task.begin or
    progress, or task.cancel (simulated)."""
    prompt_id: str | None = None
    prompt_text: str | None = None
    prompt_failed_step: int | None = None
    """The latest prompt; it is open while the task is ``running.prompting``."""
    trace_id: str | None = None
    """The W3C trace ID of the task (32 hex digits): every event about the task carries it."""

    @property
    def complete(self) -> bool:
        return m.top(self.state) == "complete"

    @property
    def stalled(self) -> bool:
        return m.leaf(self.state) == "stalled"

    @property
    def waiting_for(self) -> str | None:
        """What a stalled task waits for (BD-89), else ``None``."""
        if not self.stalled:
            return None
        return WATCHED.get(self.state.replace(".stalled", ".waiting")) or WATCHED.get(
            self.state.replace(".stalled", ".executing")
        )

    @property
    def prompt_open(self) -> bool:
        return self.state == "running.prompting" and self.prompt_id is not None

    def watchdog_due(self) -> datetime | None:
        """When the watchdog fires if nothing arrives, or ``None`` if it isn't watching."""
        if self.state not in WATCHED or self.watch_since is None:
            return None
        return self.watch_since + timedelta(seconds=WATCHDOG_S)


@dataclass
class Activity:
    """A template activity of one contact execution (TemplateActivityStates)."""

    activity_id: str
    procedure_id: str
    arguments: dict[str, Any]
    position: int
    phase: str  # aos or los, from the earliest start's reference
    earliest_start: datetime
    expected_duration_s: float
    bound: datetime
    scope: str
    constraints: list[str]
    hazardous: bool
    invalid: bool = False
    state: str = m.TEMPLATE_ACTIVITY.start
    result: str | None = None
    reason: str | None = None
    task_id: str | None = None
    approval_id: str | None = None
    approval: str | None = None
    """A hazardous activity's approval: ``requested``, ``granted`` or ``denied`` (REQ-023)."""

    @property
    def complete(self) -> bool:
        return m.top(self.state) == "complete"


@dataclass
class DynamicApproval:
    """A hazardous dynamic activity's approval for one contact (REQ-023, BD-101, D-26).

    ``approval``: ``requested``; then ``granted`` or ``denied`` by the Ops Lead, or
    ``missing`` at the deadline (the contact's ``contact.start``); a grant ``lapsed`` at
    ``contact.stop`` if the activity didn't run in the contact.
    """

    approval_id: str
    activity_id: str
    procedure_id: str
    approval: str = "requested"

    def to_json(self) -> dict[str, str]:
        return {
            "approval_id": self.approval_id,
            "activity_id": self.activity_id,
            "procedure_id": self.procedure_id,
            "approval": self.approval,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> DynamicApproval:
        return cls(
            str(raw["approval_id"]),
            str(raw["activity_id"]),
            str(raw["procedure_id"]),
            str(raw["approval"]),
        )


@dataclass
class ContactExecution:
    """passplan-executive's run of one contact (ContactExecutionStates)."""

    contact_execution_id: str
    scid: str
    contact_id: str
    schedule_version: int
    contact_type: str
    antenna: str
    aos: datetime
    los: datetime
    state: str = m.CONTACT.start
    result: str | None = None
    reason: str | None = None
    held: bool = False
    cancelled_at: datetime | None = None
    template_version: int | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    activities: list[Activity] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)
    executions: dict[str, Execution] = field(default_factory=dict)
    refusals: dict[str, str] = field(default_factory=dict)
    """Why each dynamic activity didn't start in this contact, the latest reason."""
    dynamic_tried: list[str] = field(default_factory=list)
    """Dynamic activities started in this contact: not selected again in it (BD-77)."""
    held_up_alerted: bool = False
    """``contact-held-up`` was raised: an earlier contact's task commands the spacecraft
    (BD-90); once per contact execution."""
    dynamic_approvals_requested: bool = False
    """The approval requests for the hazardous dynamic activities listed at this contact's
    request time went out (once per contact, BD-101)."""
    dynamic_approvals: list[DynamicApproval] = field(default_factory=list)
    """This contact's approvals of hazardous dynamic activities (BD-101)."""

    @property
    def start_at(self) -> datetime:
        return self.aos - START_LEAD

    @property
    def stop_at(self) -> datetime:
        return self.los + START_LEAD

    @property
    def phase(self) -> str:
        return m.top(self.state)

    @property
    def finished(self) -> bool:
        """Complete, rejected or cancelled: nothing more happens to it."""
        return self.phase in ("complete", "rejected", "cancelled")

    @property
    def delete_at(self) -> datetime:
        """When a finished contact execution is deleted (REQ-052)."""
        return self.stop_at + KEEP_COMPLETE

    def activity(self, activity_id: str) -> Activity | None:
        return next((a for a in self.activities if a.activity_id == activity_id), None)

    def dynamic_approval(self, activity_id: str) -> DynamicApproval | None:
        """This contact's approval of a hazardous dynamic activity, if one was requested."""
        return next((a for a in self.dynamic_approvals if a.activity_id == activity_id), None)

    def task(self, task_id: str) -> Task | None:
        return next((t for t in self.tasks if t.task_id == task_id), None)

    def task_of_execution(self, execution_id: str) -> Task | None:
        return next((t for t in self.tasks if execution_id in t.executions), None)

    def open_task(self) -> Task | None:
        """The task in progress: one at a time per contact (REQ-032)."""
        return next((t for t in self.tasks if not t.complete), None)

    def task_of_activity(self, activity_id: str) -> Task | None:
        """The latest task of an activity in this contact."""
        return next((t for t in reversed(self.tasks) if t.activity_id == activity_id), None)

    def in_window(self, now: datetime) -> bool:
        """``now`` is inside the dynamic window."""
        return (
            self.window_start is not None
            and self.window_end is not None
            and self.window_start <= now < self.window_end
        )


def absolute(ref: TimeRef, aos: datetime, los: datetime) -> datetime:
    return (aos if ref.ref == "aos" else los) + timedelta(seconds=ref.offset_s)


def build_activities(
    template: Template, catalog: Catalog, aos: datetime, los: datetime
) -> list[Activity]:
    """The template's activities with their absolute times and bounds (REQ-001, REQ-002).

    Bounds (BD-18): LOS for spacecraft activities, ``contact.stop`` for ground ones. An
    activity whose procedure is unknown or retired is built invalid; it never starts.
    """
    built: list[Activity] = []
    for position, item in enumerate(template.document.activities):
        procedure = catalog.procedure(item.procedure_id)
        scope = procedure.scope if procedure else "spacecraft"
        built.append(
            Activity(
                activity_id=item.activity_id,
                procedure_id=item.procedure_id,
                arguments=dict(item.arguments),
                position=position,
                phase=item.earliest_start.ref,
                earliest_start=absolute(item.earliest_start, aos, los),
                expected_duration_s=procedure.expected_duration_s if procedure else 0.0,
                bound=los if scope == "spacecraft" else los + START_LEAD,
                scope=scope,
                constraints=list(procedure.constraints) if procedure else [],
                hazardous=procedure.hazardous if procedure else False,
                invalid=procedure is None,
            )
        )
    return built


def time_fit(now: datetime, expected_duration_s: float, bound: datetime) -> bool:
    """REQ-022: now + expected duration + margin is no later than the bound."""
    return now + timedelta(seconds=expected_duration_s + FIT_MARGIN_S) <= bound


def in_scope(scope: str, contact: ContactExecution, now: datetime) -> bool:
    """REQ-026: spacecraft tasks between AOS and LOS, ground tasks between contact.start
    and contact.stop."""
    if scope == "spacecraft":
        return contact.aos <= now < contact.los
    return contact.start_at <= now < contact.stop_at


def grade(contact: ContactExecution) -> tuple[bool, str]:
    """Whether the contact passes, and why (REQ-047, BD-12, BD-34).

    Pass: every template activity passed, every task that ran passed, and at least one task
    ran or the template has no activities.
    """
    for activity in contact.activities:
        if activity.result != "pass":
            why = f": {activity.reason}" if activity.reason else ""
            return False, f"{activity.activity_id} {activity.result or 'not run'}{why}"
    for task in contact.tasks:
        if task.result != "pass":
            why = f": {task.reason}" if task.reason else ""
            return False, f"{task.activity_id} {task.result}{why}"
    if not contact.tasks and contact.activities:
        return False, "no task ran"
    return True, "all activities passed"


# ---------------------------------------------------------------- dynamic list


@dataclass
class DynamicActivity:
    """One activity on a spacecraft's dynamic list (DynamicActivityStates)."""

    activity_id: str
    procedure_id: str
    arguments: dict[str, Any]
    state: str = m.DYNAMIC_ACTIVITY.start
    removal_requested: bool = False
    invalid_reported: bool = False
    added_at: datetime | None = None
    """When it was added to the list (BD-54): an ``spc-load`` covers the next UTC day."""
    at_risk_reported: bool = False
    """``load-at-risk`` and ``contact.request`` were sent for this load (once, BD-36)."""

    @property
    def is_load(self) -> bool:
        return self.procedure_id == SPC_LOAD and self.added_at is not None

    @property
    def load_day(self) -> datetime | None:
        """The 00:00:00Z that starts the day an ``spc-load`` covers: the first that comes
        after it was added (BD-38)."""
        if not self.is_load or self.added_at is None:
            return None
        return load_day_start(self.added_at)

    def expired(self, now: datetime) -> bool:
        """An ``spc-load`` whose day has ended is never started (REQ-027, BD-54)."""
        day = self.load_day
        return day is not None and now >= day + timedelta(days=1)

    def to_doc(self) -> dict[str, Any]:
        return {
            "activity_id": self.activity_id,
            "procedure_id": self.procedure_id,
            "arguments": self.arguments,
            "state": self.state,
            "removal_requested": self.removal_requested,
            "invalid_reported": self.invalid_reported,
            "added_at": format_time(self.added_at) if self.added_at else None,
            "at_risk_reported": self.at_risk_reported,
        }

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> DynamicActivity:
        return cls(
            activity_id=doc["activity_id"],
            procedure_id=doc["procedure_id"],
            arguments=dict(doc.get("arguments", {})),
            state=doc.get("state", m.DYNAMIC_ACTIVITY.start),
            removal_requested=bool(doc.get("removal_requested", False)),
            invalid_reported=bool(doc.get("invalid_reported", False)),
            added_at=parse_time(doc["added_at"]) if doc.get("added_at") else None,
            at_risk_reported=bool(doc.get("at_risk_reported", False)),
        )


def load_day_start(added_at: datetime) -> datetime:
    """The first 00:00:00Z after ``added_at`` (BD-38)."""
    midnight = added_at.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(days=1)


LOAD_ACTIVE_TOLERANCE = timedelta(seconds=2)
"""One telemetry frame: a state report sampled later than this after an upload passed must
show its ``schedule_version`` (REQ-011, BD-107)."""


@dataclass
class UploadedLoad:
    """The latest ``spc-load`` whose task passed (REQ-011, BD-107): uploaded, which is not
    the same as active (the ``schedule_version`` the spacecraft reports)."""

    schedule_version: int
    load_date: str | None
    activity_id: str
    uploaded_at: datetime
    not_active_alerted: bool = False
    """``load-at-risk`` was raised for this load: once per load."""

    def not_active(self, telemetry: Telemetry | None) -> int | None:
        """The older ``schedule_version`` a report sampled more than the tolerance after the
        upload shows, or ``None`` (no such report, or it shows this version or a later)."""
        if telemetry is None or telemetry.sampled_at <= self.uploaded_at + LOAD_ACTIVE_TOLERANCE:
            return None
        reported = telemetry.values.get("schedule_version")
        if not isinstance(reported, int) or isinstance(reported, bool):
            return None
        return reported if reported < self.schedule_version else None

    def to_doc(self) -> dict[str, Any]:
        return {
            "schedule_version": self.schedule_version,
            "load_date": self.load_date,
            "activity_id": self.activity_id,
            "uploaded_at": format_time(self.uploaded_at),
            "not_active_alerted": self.not_active_alerted,
        }

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> UploadedLoad:
        return cls(
            schedule_version=int(doc["schedule_version"]),
            load_date=doc.get("load_date"),
            activity_id=str(doc["activity_id"]),
            uploaded_at=parse_time(doc["uploaded_at"]),
            not_active_alerted=bool(doc.get("not_active_alerted", False)),
        )


@dataclass
class Spacecraft:
    """Everything passplan-executive keeps for one spacecraft."""

    scid: str
    passplan_mode: str = m.PASSPLAN_MODE.start
    dynamic_list_mode: str = m.DYNAMIC_LIST_MODE.start
    commanding: str = m.COMMANDING.start
    commanding_execution_id: str | None = None
    schedule_version: int | None = None
    list_version: int | None = None
    dynamic: list[DynamicActivity] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    """Activities that left the list here (passed or removed), until a list arrives that
    no longer has them: an older list must not bring them back."""
    contacts: dict[str, ContactExecution] = field(default_factory=dict)
    telemetry: Telemetry | None = None
    uploaded_load: UploadedLoad | None = None

    @property
    def paused(self) -> bool:
        """PassplanMode ``paused``: no task starts (BD-44, REQ-040)."""
        return self.passplan_mode == "paused"

    def by_contact_id(self, contact_id: str) -> ContactExecution | None:
        return next((c for c in self.contacts.values() if c.contact_id == contact_id), None)

    def dynamic_activity(self, activity_id: str) -> DynamicActivity | None:
        return next((a for a in self.dynamic if a.activity_id == activity_id), None)

    def find_task(self, task_id: str) -> tuple[ContactExecution, Task] | None:
        for contact in self.contacts.values():
            task = contact.task(task_id)
            if task is not None:
                return contact, task
        return None
