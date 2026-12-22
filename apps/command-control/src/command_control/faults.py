"""Faults on demand (design.md §6.7): request bodies and the pending faults.

A fault names a spacecraft and a procedure. It waits, in memory only, until a
``task.execute`` for that procedure and spacecraft arrives after it was accepted; it is
then bound to that execution (and to the next ``count`` such executions in all). What each
kind does once bound is up to the runner and ``ctx``:

- ``fail-step``: step ``step`` fails as it begins, with ``injected failure at step <k>``
  (a normal ``StepFailed``: the script may catch it);
- ``prompt``: when step ``step`` would begin, the execution prompts with ``text`` instead
  (the step does not start, no failed step) and never returns, like ``ctx.prompt``;
- ``stall``: ``task.begin``, the first ``task.advance`` or ``task.finish`` is held back
  ``seconds`` of simulated time;
- ``overrun``: after ``run`` returns, the execution waits ``seconds`` before it finishes;
- ``ignore-cancel``: a ``task.cancel`` is ignored: the script runs to its natural end and
  publishes its real ``task.finish`` then (``clear`` doesn't change that).

A ``prompt`` fault applies to the next execution only (it has no ``count``). Faults of
different kinds bound to one execution all apply.

When two faults of one kind bind to the same execution (for ``fail-step`` and ``prompt``,
the same step; for ``stall``, the same phase), the older one applies; both are used up.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Annotated, Literal, Self

from contracts.fields import Id
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator
from service_kit.bodies import RequestBody

MAX_SECONDS = 86400.0
"""The longest stall or overrun (simulated seconds)."""
MAX_COUNT = 1000

Seconds = Annotated[float, Field(gt=0, le=MAX_SECONDS, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=1, le=MAX_COUNT)]
Step = Annotated[int, Field(ge=1, le=1000)]
Phase = Literal["begin", "advance", "finish"]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Kind = Literal["fail-step", "prompt", "stall", "overrun", "ignore-cancel", "clear"]


class _ProcedureFault(RequestBody):
    scid: Id
    procedure_id: Id
    count: Count = 1
    """How many executions it applies to (the next ``count``)."""


class FailStepFault(_ProcedureFault):
    """Fail step ``step`` as it begins."""

    kind: Literal["fail-step"]
    step: Step


class PromptFault(RequestBody):
    """Prompt with ``text`` when step ``step`` would begin (the next execution only)."""

    kind: Literal["prompt"]
    scid: Id
    procedure_id: Id
    step: Step
    text: Text

    @property
    def count(self) -> int:
        """Always the next execution only."""
        return 1


class StallFault(_ProcedureFault):
    """Hold back ``task.begin``, the first ``task.advance`` or ``task.finish``."""

    kind: Literal["stall"]
    phase: Phase
    seconds: Seconds


class OverrunFault(_ProcedureFault):
    """Run ``seconds`` longer before finishing."""

    kind: Literal["overrun"]
    seconds: Seconds


class IgnoreCancelFault(_ProcedureFault):
    """Ignore a cancel: the script runs to its end and reports its real result."""

    kind: Literal["ignore-cancel"]


class ClearFaults(RequestBody):
    """Drop the pending faults and apply the cancels still ignored."""

    kind: Literal["clear"]


ProcedureFault = FailStepFault | PromptFault | StallFault | OverrunFault | IgnoreCancelFault
_FAULT: TypeAdapter[ProcedureFault | ClearFaults] = TypeAdapter(
    Annotated[ProcedureFault | ClearFaults, Field(discriminator="kind")]
)


class FaultRequest(RequestBody):
    """``POST /v1/faults``: ``kind`` and the fields of that kind, no others (design.md §6.7).

    ``fail-step``: scid, procedure_id, step. ``prompt``: scid, procedure_id, step, text.
    ``stall``: scid, procedure_id, phase, seconds. ``overrun``: scid, procedure_id,
    seconds. ``ignore-cancel``: scid, procedure_id. Each of these but ``prompt`` may add
    ``count`` (default 1). ``clear``: nothing else.
    """

    kind: Kind
    scid: Id | None = None
    procedure_id: Id | None = None
    step: Step | None = None
    text: Text | None = None
    phase: Phase | None = None
    seconds: Seconds | None = None
    count: Count | None = None

    @model_validator(mode="after")
    def _fields_of_the_kind(self) -> Self:
        self.fault()
        return self

    def fault(self) -> ProcedureFault | ClearFaults:
        """The fault of this kind; ``ValueError`` if a field is missing or not of the kind."""
        try:
            return _FAULT.validate_python(self.model_dump(exclude_unset=True))
        except ValidationError as exc:
            problems = [
                f"{'.'.join(str(part) for part in error['loc'][1:]) or 'body'}: {error['msg']}"
                for error in exc.errors()
            ]
            raise ValueError(f"{self.kind}: " + "; ".join(problems)) from None


class FaultAccepted(BaseModel):
    """A fault accepted (or the faults cleared)."""

    fault_id: str
    """A UUID."""
    kind: str


@dataclass
class Pending:
    fault_id: str
    fault: ProcedureFault
    remaining: int


@dataclass
class Bound:
    """The faults bound to one execution."""

    steps: dict[int, FailStepFault | PromptFault] = field(default_factory=dict)
    stalls: dict[str, float] = field(default_factory=dict)
    overrun_s: float | None = None
    ignore_cancel: bool = False
    ids: list[tuple[str, str]] = field(default_factory=list)
    """``(fault_id, kind)`` of every fault bound."""

    def add(self, fault_id: str, fault: ProcedureFault) -> None:
        self.ids.append((fault_id, fault.kind))
        match fault:
            case FailStepFault() | PromptFault():
                self.steps.setdefault(fault.step, fault)
            case StallFault():
                self.stalls.setdefault(fault.phase, fault.seconds)
            case OverrunFault():
                if self.overrun_s is None:
                    self.overrun_s = fault.seconds
            case IgnoreCancelFault():
                self.ignore_cancel = True

    def stall(self, phase: Phase) -> float | None:
        """The stall for ``phase``, once."""
        return self.stalls.pop(phase, None)

    def at_step(self, step: int) -> FailStepFault | PromptFault | None:
        """The fault for step ``step``, once."""
        return self.steps.pop(step, None)


class FaultRegistry:
    """The faults not yet bound, oldest first."""

    def __init__(self) -> None:
        self.pending: list[Pending] = []

    def add(self, fault: ProcedureFault) -> str:
        fault_id = str(uuid.uuid4())
        self.pending.append(Pending(fault_id, fault, fault.count))
        return fault_id

    def bind(self, scid: str, procedure_id: str | None) -> Bound:
        """Bind the faults for this spacecraft and procedure to a new execution."""
        bound = Bound()
        if procedure_id is None:
            return bound
        for pending in self.pending:
            fault = pending.fault
            if fault.scid == scid and fault.procedure_id == procedure_id:
                bound.add(pending.fault_id, fault)
                pending.remaining -= 1
        self.pending = [p for p in self.pending if p.remaining > 0]
        return bound

    def clear(self) -> int:
        """Drop every pending fault; how many there were."""
        dropped = len(self.pending)
        self.pending = []
        return dropped
