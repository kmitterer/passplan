"""The task execution state machine (``TaskExecutionStates`` in model/behavior.sysml).

One table row per transition of the model, with the same names. The runner fires a trigger
with the guards it knows; :meth:`Machine.fire` finds the one transition that applies, moves
to its target and returns its name, or raises :class:`InvalidTransitionError`.

How the runner maps what happens to triggers (design.md §6.3, BD-104):

- the script loaded: ``ScriptLoad``; fetching or checking it failed: ``ScriptFail``;
- a step verified: ``StepVerify``, with ``last_step`` when ``run`` then returns after step
  ``STEPS`` was verified (the pass is decided when ``run`` ends, not at the step);
- a step failed: ``StepFail``; whether it was ``recoverable`` or ``prompt_defined`` is known
  only from what the script does next: starts another step or ends otherwise
  (recoverable), calls ``ctx.prompt`` (prompt defined) or lets ``StepFailed`` escape
  (neither: ``failed``);
- ``ctx.prompt`` with no failed step: ``ScriptPrompt`` (``promptWithoutFailure``);
- ``run`` returns before step ``STEPS`` was verified: ``RunEnd`` (``endedEarly``); a step
  past ``STEPS`` starts: ``StepOverrun`` (``tooManySteps``); any other exception:
  ``ScriptError`` (``scriptError``);
- ``task.cancel``: ``TaskCancel``. A cancel for an execution ID it doesn't know creates the
  machine in ``requested`` and fires it there (``cancelledEarly``);
- a restart finds the execution not complete: ``ExecutorRestart`` (``interruptedRequested``
  or ``interruptedRunning``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Status(StrEnum):
    """Leaf states. ``executing`` and ``prompting`` are inside ``running``; ``pass``, ``fail``
    and ``cancelled`` inside ``complete``."""

    REQUESTED = "requested"
    EXECUTING = "executing"
    PROMPTING = "prompting"
    PASS = "pass"
    FAIL = "fail"
    CANCELLED = "cancelled"

    @property
    def running(self) -> bool:
        return self in (Status.EXECUTING, Status.PROMPTING)

    @property
    def complete(self) -> bool:
        return self in (Status.PASS, Status.FAIL, Status.CANCELLED)

    @property
    def api_state(self) -> str:
        """The ``state`` of ``GET /v1/executions/{id}``: requested, running, prompting,
        complete."""
        if self.complete:
            return "complete"
        if self is Status.EXECUTING:
            return "running"
        return self.value


class Trigger(StrEnum):
    SCRIPT_LOAD = "ScriptLoad"
    SCRIPT_FAIL = "ScriptFail"
    TASK_CANCEL = "TaskCancel"
    STEP_VERIFY = "StepVerify"
    STEP_FAIL = "StepFail"
    SCRIPT_PROMPT = "ScriptPrompt"
    RUN_END = "RunEnd"
    STEP_OVERRUN = "StepOverrun"
    SCRIPT_ERROR = "ScriptError"
    EXECUTOR_RESTART = "ExecutorRestart"


@dataclass(frozen=True)
class Guards:
    last_step: bool = False
    recoverable: bool = False
    prompt_defined: bool = False


RUNNING = frozenset({Status.EXECUTING, Status.PROMPTING})


@dataclass(frozen=True)
class Transition:
    name: str
    sources: frozenset[Status]
    trigger: Trigger
    target: Status
    guard: str = ""

    def applies(self, guards: Guards) -> bool:
        match self.guard:
            case "":
                return True
            case "not lastStep":
                return not guards.last_step
            case "lastStep":
                return guards.last_step
            case "recoverable":
                return guards.recoverable
            case "not recoverable and promptDefined":
                return not guards.recoverable and guards.prompt_defined
            case "not recoverable and not promptDefined":
                return not guards.recoverable and not guards.prompt_defined
        raise AssertionError(self.guard)


TRANSITIONS: tuple[Transition, ...] = (
    Transition("loaded", frozenset({Status.REQUESTED}), Trigger.SCRIPT_LOAD, Status.EXECUTING),
    Transition("unavailable", frozenset({Status.REQUESTED}), Trigger.SCRIPT_FAIL, Status.FAIL),
    Transition(
        "cancelledEarly", frozenset({Status.REQUESTED}), Trigger.TASK_CANCEL, Status.CANCELLED
    ),
    Transition(
        "interruptedRequested",
        frozenset({Status.REQUESTED}),
        Trigger.EXECUTOR_RESTART,
        Status.FAIL,
    ),
    Transition(
        "nextStep",
        frozenset({Status.EXECUTING}),
        Trigger.STEP_VERIFY,
        Status.EXECUTING,
        "not lastStep",
    ),
    Transition(
        "recover", frozenset({Status.EXECUTING}), Trigger.STEP_FAIL, Status.EXECUTING, "recoverable"
    ),
    Transition(
        "prompt",
        frozenset({Status.EXECUTING}),
        Trigger.STEP_FAIL,
        Status.PROMPTING,
        "not recoverable and promptDefined",
    ),
    Transition(
        "promptWithoutFailure",
        frozenset({Status.EXECUTING}),
        Trigger.SCRIPT_PROMPT,
        Status.PROMPTING,
    ),
    Transition("lastStepVerified", RUNNING, Trigger.STEP_VERIFY, Status.PASS, "lastStep"),
    Transition(
        "failed",
        RUNNING,
        Trigger.STEP_FAIL,
        Status.FAIL,
        "not recoverable and not promptDefined",
    ),
    Transition("endedEarly", frozenset({Status.EXECUTING}), Trigger.RUN_END, Status.FAIL),
    Transition("tooManySteps", frozenset({Status.EXECUTING}), Trigger.STEP_OVERRUN, Status.FAIL),
    Transition("scriptError", frozenset({Status.EXECUTING}), Trigger.SCRIPT_ERROR, Status.FAIL),
    Transition("cancelledRunning", RUNNING, Trigger.TASK_CANCEL, Status.CANCELLED),
    Transition("interruptedRunning", RUNNING, Trigger.EXECUTOR_RESTART, Status.FAIL),
)


class InvalidTransitionError(RuntimeError):
    """No transition of the model applies."""


@dataclass
class Machine:
    """One execution's state."""

    status: Status = Status.REQUESTED
    history: list[str] = field(default_factory=list)

    def find(self, trigger: Trigger, guards: Guards | None = None) -> Transition | None:
        """The transition that applies, or ``None``."""
        guards = guards or Guards()
        for transition in TRANSITIONS:
            if (
                self.status in transition.sources
                and transition.trigger is trigger
                and transition.applies(guards)
            ):
                return transition
        return None

    def can_fire(self, trigger: Trigger, guards: Guards | None = None) -> bool:
        return self.find(trigger, guards) is not None

    def fire(self, trigger: Trigger, guards: Guards | None = None) -> str:
        transition = self.find(trigger, guards)
        if transition is None:
            raise InvalidTransitionError(f"{trigger} in {self.status}")
        self.status = transition.target
        self.history.append(transition.name)
        return transition.name
