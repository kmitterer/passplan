"""The spacecraft of the scenario: ``content/scenarios/<name>.yaml`` (design.md §6.1, §6.4).

spacecraft reads only the SCIDs; the rest of the file belongs to sim-clock and
mission-planning.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from contracts.fields import Id, is_valid_id
from pydantic import BaseModel, ConfigDict, Field


class Vehicle(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scid: Id


class Scenario(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: Id
    spacecraft: Annotated[list[Vehicle], Field(min_length=1)]

    @property
    def scids(self) -> list[str]:
        return [vehicle.scid for vehicle in self.spacecraft]


def load_scids(content_dir: Path, name: str) -> list[str]:
    """The SCIDs of ``<content_dir>/scenarios/<name>.yaml``; ``ValueError`` if it isn't valid."""
    if not is_valid_id(name) or name.startswith("."):
        raise ValueError("invalid scenario name")
    path = content_dir / "scenarios" / f"{name}.yaml"
    try:
        with path.open(encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("scenario not readable") from exc
    scids = Scenario.model_validate(data).scids  # ValidationError is a ValueError
    if len(set(scids)) != len(scids):
        raise ValueError("a SCID is listed twice")
    return scids
