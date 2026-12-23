"""Scenario files: ``content/scenarios/<name>.yaml`` (design.md §3, §6.8, REQ-703).

sim-clock reads the clock section and the scripted faults.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from contracts import MAX_SPEED, Timestamp
from contracts.fields import is_valid_id
from pydantic import BaseModel, ConfigDict, Field, field_validator

FAULT_TARGETS = ("command-control", "ground", "spacecraft")
FaultTarget = Literal["command-control", "ground", "spacecraft"]


class ScenarioClock(BaseModel):
    """Where simulated time starts, and how fast."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_time: Timestamp
    speed: float = Field(gt=0, le=MAX_SPEED)
    paused: bool = False


class ScenarioFault(BaseModel):
    """A scripted fault (design.md §6.8): ``fault`` is posted to the ``target`` emulator's
    ``POST /v1/faults`` once simulated time reaches ``at``. The body is the emulator's to
    check: here it only needs a ``kind``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    at: Timestamp
    target: FaultTarget
    fault: dict[str, Any] = Field(description="A design.md §6.7 fault body, with its `kind`")

    @field_validator("fault")
    @classmethod
    def _has_kind(cls, value: dict[str, Any]) -> dict[str, Any]:
        kind = value.get("kind")
        if not isinstance(kind, str) or not kind:
            raise ValueError("the fault needs a kind")
        return value

    @property
    def kind(self) -> str:
        return str(self.fault["kind"])


class Scenario(BaseModel):
    """What sim-clock reads of a scenario; the emulators read the rest."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str
    clock: ScenarioClock
    faults: tuple[ScenarioFault, ...] = ()

    @field_validator("faults", mode="before")
    @classmethod
    def _none_is_empty(cls, value: Any) -> Any:
        return () if value is None else value


def load_scenario(content_dir: Path, name: str) -> Scenario:
    """Read ``<content_dir>/scenarios/<name>.yaml``. The name must be an ID."""
    if not is_valid_id(name) or name.startswith("."):
        raise ValueError("invalid scenario name")
    path = content_dir / "scenarios" / f"{name}.yaml"
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return Scenario.model_validate(data)
