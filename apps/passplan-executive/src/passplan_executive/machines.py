"""The state machines of ``model/behavior.sysml``, as tables (design.md §4.1).

One :class:`Table` per ``state def``, one :class:`Transition` per ``transition`` of the
model, with the model's names for states, triggers, guards and transitions. A state is a
dotted path, ``running.executing`` for ``executing`` inside ``running``; a transition whose
source is a composite state applies in every substate, and a composite target is entered at
its initial substate (the model's ``entry; then ...``).

:meth:`Table.fire` finds the one transition that applies to a state, a trigger and the guard
values, and returns it; :class:`InvalidTransitionError` when none does (a refused event).
Guards are named after the model's attributes and event fields: ``checksPass``,
``result`` (``pass``, ``fail`` or ``cancelled``), ``removalRequested``, ...
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

Guard = Callable[[Mapping[str, Any]], bool]


class InvalidTransitionError(RuntimeError):
    """No transition of the model applies: the event is refused in this state."""


def _always(_: Mapping[str, Any]) -> bool:
    return True


def flag(name: str, expected: bool = True) -> Guard:
    """The guard ``name`` (or ``not name``)."""

    def check(guards: Mapping[str, Any]) -> bool:
        return bool(guards.get(name, False)) is expected

    return check


def result_is(*results: str) -> Guard:
    """The guard ``c.result == ...`` (any of ``results``)."""

    def check(guards: Mapping[str, Any]) -> bool:
        return guards.get("result") in results

    return check


def all_of(*checks: Guard) -> Guard:
    def check(guards: Mapping[str, Any]) -> bool:
        return all(c(guards) for c in checks)

    return check


def not_(inner: Guard) -> Guard:
    """The guard ``not (...)``."""

    def check(guards: Mapping[str, Any]) -> bool:
        return not inner(guards)

    return check


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    trigger: str
    target: str
    guard: Guard = _always
    guard_text: str = ""

    def leaves(self, current: str) -> bool:
        return current == self.source or current.startswith(self.source + ".")


@dataclass(frozen=True)
class Table:
    """One state machine: its initial state, composite states' initial substates and
    transitions, in the model's order."""

    name: str
    initial: str
    transitions: tuple[Transition, ...]
    substates: Mapping[str, str] = field(default_factory=dict)

    def enter(self, target: str) -> str:
        """The leaf state reached by entering ``target``."""
        while target in self.substates:
            target = f"{target}.{self.substates[target]}"
        return target

    @property
    def start(self) -> str:
        return self.enter(self.initial)

    def find(self, current: str, trigger: str, guards: Mapping[str, Any]) -> Transition:
        for transition in self.transitions:
            if (
                transition.trigger == trigger
                and transition.leaves(current)
                and transition.guard(guards)
            ):
                return transition
        raise InvalidTransitionError(f"{self.name}: {trigger} refused in {current}")

    def fire(self, current: str, trigger: str, **guards: Any) -> tuple[Transition, str]:
        """The transition that applies and the leaf state it reaches."""
        transition = self.find(current, trigger, guards)
        return transition, self.enter(transition.target)

    def can_fire(self, current: str, trigger: str, **guards: Any) -> bool:
        try:
            self.find(current, trigger, guards)
        except InvalidTransitionError:
            return False
        return True


def top(path: str) -> str:
    """The top-level state of a leaf path: ``complete`` for ``complete.pass``."""
    return path.split(".", 1)[0]


def leaf(path: str) -> str:
    """The last part of a path: ``pass`` for ``complete.pass``."""
    return path.rsplit(".", 1)[-1]


T = Transition
NOT_PASS = result_is("fail", "cancelled")

# ---------------------------------------------------------------- ContactExecutionStates

CONTACT = Table(
    "ContactExecutionStates",
    initial="scheduled",
    substates={"active": "automated"},
    transitions=(
        T("overlap", "scheduled", "ContactReject", "rejected"),
        T("removed", "scheduled", "ContactCancel", "cancelled"),
        T("opened", "scheduled", "ContactStart", "active"),
        T("hold", "active.automated", "ContactHold", "active.held"),
        T("resume", "active.held", "ContactResume", "active.automated"),
        T(
            "closeSkipped",
            "active",
            "ContactStop",
            "complete.skipped",
            flag("pausedWithNoTaskRun"),
            "pausedWithNoTaskRun",
        ),
        T(
            "closePass",
            "active",
            "ContactStop",
            "complete.pass",
            all_of(flag("pausedWithNoTaskRun", False), flag("gradedPass")),
            "not pausedWithNoTaskRun and gradedPass",
        ),
        T(
            "closeFail",
            "active",
            "ContactStop",
            "complete.fail",
            all_of(flag("pausedWithNoTaskRun", False), flag("gradedPass", False)),
            "not pausedWithNoTaskRun and not gradedPass",
        ),
    ),
)

# ---------------------------------------------------------------- TemplateActivityStates

TEMPLATE_ACTIVITY = Table(
    "TemplateActivityStates",
    initial="planned",
    transitions=(
        T(
            "due",
            "planned",
            "ActivityDue",
            "executing",
            all_of(
                flag("spacecraftOperating"),
                flag("contactAutomated"),
                flag("approved"),
                flag("checksPass"),
            ),
            "spacecraftOperating and contactAutomated and approved and checksPass",
        ),
        T(
            "dueFailsChecks",
            "planned",
            "ActivityDue",
            "complete.cancelled",
            all_of(
                flag("spacecraftOperating"),
                flag("contactAutomated"),
                not_(all_of(flag("approved"), flag("checksPass"))),
            ),
            "spacecraftOperating and contactAutomated and not (approved and checksPass)",
        ),
        T(
            "operatorStart",
            "planned",
            "ActivityStartCommand",
            "executing",
            all_of(flag("spacecraftOperating"), flag("approved"), flag("checksPass")),
            "spacecraftOperating and approved and checksPass",
        ),
        T("operatorCancel", "planned", "CancelCommand", "complete.cancelled"),
        # The approval deadline is absolute: no hold or pause guard (D-27, REQ-023).
        T("approvalMissing", "planned", "ApprovalDeadline", "complete.cancelled"),
        T(
            "approvalDenied",
            "planned",
            "ApprovalDecision",
            "complete.cancelled",
            flag("granted", False),
            "not granted",
        ),
        T("unresolved", "planned", "ContactStop", "complete.cancelled"),
        T("taskPassed", "executing", "TaskComplete", "complete.pass", result_is("pass")),
        T("taskFailed", "executing", "TaskComplete", "complete.fail", result_is("fail")),
        T(
            "taskCancelled",
            "executing",
            "TaskComplete",
            "complete.cancelled",
            result_is("cancelled"),
        ),
    ),
)

# ---------------------------------------------------------------- TaskStates

TASK = Table(
    "TaskStates",
    initial="starting",
    substates={
        "starting": "waiting",
        "running": "executing",
        "retrying": "waiting",
        "cancelling": "waiting",
    },
    transitions=(
        T("stallStart", "starting.waiting", "Watchdog", "starting.stalled"),
        T("begun", "starting.waiting", "TaskBegin", "running"),
        T("begunAfterStall", "starting.stalled", "TaskBegin", "running"),
        T("notBegun", "starting", "TaskFinish", "complete.fail", NOT_PASS, "result != pass"),
        T("advance", "running.executing", "TaskAdvance", "running.executing"),
        T("watchdog", "running.executing", "Watchdog", "running.stalled"),
        T("recover", "running.stalled", "TaskAdvance", "running.executing"),
        T("prompt", "running.executing", "TaskPrompt", "running.prompting"),
        T("promptAfterStall", "running.stalled", "TaskPrompt", "running.prompting"),
        T("cancelStarting", "starting", "CancelCommand", "cancelling"),
        T(
            "retry",
            "running.prompting",
            "PromptRespond",
            "retrying",
            all_of(lambda g: g.get("choice") == "retry", flag("retryChecksPass")),
            "choice == retry and retryChecksPass",
        ),
        T(
            "cancelResponse",
            "running.prompting",
            "PromptRespond",
            "cancelling",
            lambda g: g.get("choice") == "cancel",
            "choice == cancel",
        ),
        T("cancelRunning", "running", "CancelCommand", "cancelling"),
        T("finishPass", "running", "TaskFinish", "complete.pass", result_is("pass")),
        T("finishFail", "running", "TaskFinish", "complete.fail", result_is("fail")),
        T("stallRetry", "retrying.waiting", "Watchdog", "retrying.stalled"),
        T(
            "retryConfirmed",
            "retrying.waiting",
            "TaskFinish",
            "starting",
            flag("retryChecksPass"),
            "retryChecksPass",
        ),
        T(
            "retryConfirmedAfterStall",
            "retrying.stalled",
            "TaskFinish",
            "starting",
            flag("retryChecksPass"),
            "retryChecksPass",
        ),
        T(
            "retryTooLate",
            "retrying",
            "TaskFinish",
            "complete.cancelled",
            flag("retryChecksPass", False),
            "not retryChecksPass",
        ),
        T("cancelRetrying", "retrying", "CancelCommand", "cancelling"),
        T("stallCancel", "cancelling.waiting", "Watchdog", "cancelling.stalled"),
        T("passedBeforeCancel", "cancelling", "TaskFinish", "complete.pass", result_is("pass")),
        T(
            "cancelConfirmed",
            "cancelling",
            "TaskFinish",
            "complete.cancelled",
            NOT_PASS,
            "result != pass",
        ),
        T("stopStarting", "starting", "ContactStop", "complete.cancelled"),
        T("stopRunning", "running", "ContactStop", "complete.cancelled"),
        T("stopRetrying", "retrying", "ContactStop", "complete.cancelled"),
        T("stopCancelling", "cancelling", "ContactStop", "complete.cancelled"),
    ),
)

# ---------------------------------------------------------------- TaskExecutionStates
# passplan-executive's mirror of command-control's execution, from its task events:
# task.begin is ScriptLoad, task.advance a StepVerify that isn't the last, task.prompt a
# StepFail with a prompt when it has a failed_step and a ScriptPrompt when it hasn't (BD-104),
# and task.finish the ending (pass: lastStepVerified; fail: failed, or unavailable before any
# begin, whichever path command-control took; cancelled: cancelledEarly or cancelledRunning).
# RunEnd, StepOverrun, ScriptError and ExecutorRestart are command-control's own: no task
# event tells them apart from failed.

TASK_EXECUTION = Table(
    "TaskExecutionStates",
    initial="requested",
    substates={"running": "executing"},
    transitions=(
        T("loaded", "requested", "ScriptLoad", "running"),
        T("unavailable", "requested", "ScriptFail", "complete.fail"),
        T("cancelledEarly", "requested", "TaskCancel", "complete.cancelled"),
        T("interruptedRequested", "requested", "ExecutorRestart", "complete.fail"),
        T(
            "nextStep",
            "running.executing",
            "StepVerify",
            "running.executing",
            flag("lastStep", False),
            "not lastStep",
        ),
        T(
            "recover",
            "running.executing",
            "StepFail",
            "running.executing",
            flag("recoverable"),
            "recoverable",
        ),
        T(
            "prompt",
            "running.executing",
            "StepFail",
            "running.prompting",
            all_of(flag("recoverable", False), flag("promptDefined")),
            "not recoverable and promptDefined",
        ),
        T("promptWithoutFailure", "running.executing", "ScriptPrompt", "running.prompting"),
        T(
            "lastStepVerified",
            "running",
            "StepVerify",
            "complete.pass",
            flag("lastStep"),
            "lastStep",
        ),
        T(
            "failed",
            "running",
            "StepFail",
            "complete.fail",
            all_of(flag("recoverable", False), flag("promptDefined", False)),
            "not recoverable and not promptDefined",
        ),
        T("endedEarly", "running.executing", "RunEnd", "complete.fail"),
        T("tooManySteps", "running.executing", "StepOverrun", "complete.fail"),
        T("scriptError", "running.executing", "ScriptError", "complete.fail"),
        T("cancelledRunning", "running", "TaskCancel", "complete.cancelled"),
        T("interruptedRunning", "running", "ExecutorRestart", "complete.fail"),
    ),
)

# ---------------------------------------------------------------- DynamicActivityStates

DYNAMIC_ACTIVITY = Table(
    "DynamicActivityStates",
    initial="listed",
    transitions=(
        T(
            "select",
            "listed",
            "ActivitySelect",
            "executing",
            all_of(
                flag("spacecraftOperating"),
                flag("contactAutomated"),
                flag("listAutomated"),
                flag("approved"),
            ),
            "spacecraftOperating and contactAutomated and listAutomated and approved",
        ),
        T(
            "operatorStart",
            "listed",
            "ActivityStartCommand",
            "executing",
            all_of(flag("spacecraftOperating"), flag("approved")),
            "spacecraftOperating and approved",
        ),
        T("removeListed", "listed", "ActivityDelist", "removed"),
        T("removeWhileExecuting", "executing", "ActivityDelist", "executing"),
        T("passed", "executing", "TaskComplete", "removed", result_is("pass")),
        T(
            "relisted",
            "executing",
            "TaskComplete",
            "listed",
            all_of(NOT_PASS, flag("removalRequested", False)),
            "result != pass and not removalRequested",
        ),
        T(
            "removedAfterTask",
            "executing",
            "TaskComplete",
            "removed",
            all_of(NOT_PASS, flag("removalRequested")),
            "result != pass and removalRequested",
        ),
    ),
)

# ---------------------------------------------------------------- SpacecraftCommanding

COMMANDING = Table(
    "SpacecraftCommanding",
    initial="free",
    transitions=(
        T("taken", "free", "TaskExecute", "commanded", flag("scopeSpacecraft"), "scopeSpacecraft"),
        T("released", "commanded", "TaskFinish", "free", flag("sameExecution"), "sameExecution"),
    ),
)

# ---------------------------------------------------------------- PassplanMode, DynamicListMode

PASSPLAN_MODE = Table(
    "PassplanMode",
    initial="operating",
    transitions=(
        T("pause", "operating", "PassplanPause", "paused"),
        T("resume", "paused", "PassplanResume", "operating"),
    ),
)

DYNAMIC_LIST_MODE = Table(
    "DynamicListMode",
    initial="automated",
    transitions=(
        T("toManual", "automated", "DynamicListModeSet", "manual", flag("manual"), "m.manual"),
        T(
            "toAutomated",
            "manual",
            "DynamicListModeSet",
            "automated",
            flag("manual", False),
            "not m.manual",
        ),
    ),
)

TABLES: tuple[Table, ...] = (
    CONTACT,
    TEMPLATE_ACTIVITY,
    TASK,
    TASK_EXECUTION,
    DYNAMIC_ACTIVITY,
    COMMANDING,
    PASSPLAN_MODE,
    DYNAMIC_LIST_MODE,
)
