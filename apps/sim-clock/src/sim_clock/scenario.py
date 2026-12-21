"""Scenario files: ``content/scenarios/<name>.yaml`` (design.md §3, REQ-703).

Increment 1 reads only the clock section.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from contracts import MAX_SPEED, Timestamp
from contracts.fields import is_valid_id
from pydantic import BaseModel, ConfigDict, Field


class ScenarioClock(BaseModel):
    """Where simulated time starts, and how fast."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_time: Timestamp
    speed: float = Field(gt=0, le=MAX_SPEED)
    paused: bool = False


class Scenario(BaseModel):
    """A scenario. Later increments add spacecraft, antennas, visibilities and faults."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str
    clock: ScenarioClock


def load_scenario(content_dir: Path, name: str) -> Scenario:
    """Read ``<content_dir>/scenarios/<name>.yaml``. The name must be an ID."""
    if not is_valid_id(name) or name.startswith("."):
        raise ValueError("invalid scenario name")
    path = content_dir / "scenarios" / f"{name}.yaml"
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return Scenario.model_validate(data)
