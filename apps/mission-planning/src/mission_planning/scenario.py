"""The scenario file and its visibilities (design.md §6.1, REQ-703).

``content/scenarios/<name>.yaml`` names the spacecraft, the ground sites and their antennas,
the visibility file (relative to the scenario file), the planning settings and the extra
activities Mission Planning adds. Unknown top-level sections are ignored (``faults`` come
with increment 7); everything Mission Planning uses is checked.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Annotated, Literal

import yaml
from contracts import Arguments
from contracts.catalog import CATALOG_ID_PATTERN, CatalogId, ContactType
from contracts.fields import Id, Timestamp, parse_time
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CATALOG_ID_RE = re.compile(CATALOG_ID_PATTERN)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScenarioClock(BaseModel):
    """The clock section, read by sim-clock."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    start_time: Timestamp


class Spacecraft(_Strict):
    scid: Id
    dynamic_list_mode: Literal["automated", "manual"] = "automated"
    passplan_mode: Literal["operating", "paused"] = "operating"


class Site(_Strict):
    site: Id
    antennas: Annotated[list[Id], Field(min_length=1)]


class Planning(_Strict):
    daily_at: time
    turnaround_s: Annotated[int, Field(ge=0)]
    contact_type: ContactType


class ScenarioActivity(_Strict):
    """An extra activity Mission Planning adds at ``at`` (simulated)."""

    at: Timestamp
    scid: Id
    procedure_id: CatalogId
    arguments: Arguments = Field(default_factory=dict)


class Scenario(BaseModel):
    """The parts of a scenario file Mission Planning uses."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: Id
    clock: ScenarioClock
    spacecraft: Annotated[list[Spacecraft], Field(min_length=1)]
    sites: Annotated[list[Site], Field(min_length=1)]
    visibilities: str
    planning: Planning
    activities: list[ScenarioActivity] = Field(default_factory=list)

    @field_validator("spacecraft")
    @classmethod
    def _unique_scids(cls, value: list[Spacecraft]) -> list[Spacecraft]:
        scids = [s.scid for s in value]
        if len(scids) != len(set(scids)):
            raise ValueError("SCIDs must be unique")
        return value

    @model_validator(mode="after")
    def _references(self) -> Scenario:
        antennas = [a for site in self.sites for a in site.antennas]
        if len(antennas) != len(set(antennas)):
            raise ValueError("antenna names must be unique across sites")
        scids = {s.scid for s in self.spacecraft}
        for activity in self.activities:
            if activity.scid not in scids:
                raise ValueError("an activity names a spacecraft not in the scenario")
        return self

    @property
    def scids(self) -> list[str]:
        return [s.scid for s in self.spacecraft]


@dataclass(frozen=True, slots=True)
class Visibility:
    """One row of the visibility file: a spacecraft can be seen from a site."""

    scid: str
    site: str
    aos: datetime
    los: datetime
    contact_type: str | None


class ScenarioError(ValueError):
    """The scenario or its visibility file is not valid."""


def scenario_path(content_dir: Path, name: str) -> Path:
    return content_dir / "scenarios" / f"{name}.yaml"


def load_scenario(content_dir: Path, name: str) -> tuple[Scenario, list[Visibility]]:
    """Read and check the scenario and its visibilities."""
    path = scenario_path(content_dir, name)
    try:
        data = yaml.safe_load(path.read_bytes())
        scenario = Scenario.model_validate(data)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ScenarioError(f"scenario {name!r} is not valid") from exc
    visibility_path = (path.parent / scenario.visibilities).resolve()
    try:
        text = visibility_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ScenarioError("the visibility file cannot be read") from exc
    return scenario, parse_visibilities(text)


def parse_visibilities(text: str) -> list[Visibility]:
    """Rows ``scid,site,aos,los[,contact_type]`` with a header line."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None or [h.strip() for h in header[:4]] != ["scid", "site", "aos", "los"]:
        raise ScenarioError("the visibility file needs the header scid,site,aos,los")
    rows: list[Visibility] = []
    for number, row in enumerate(reader, start=2):
        if not row or all(not cell.strip() for cell in row):
            continue
        try:
            scid, site, aos, los = (cell.strip() for cell in row[:4])
            contact_type = row[4].strip() if len(row) > 4 and row[4].strip() else None
            if contact_type is not None and not CATALOG_ID_RE.fullmatch(contact_type):
                raise ValueError("contact type")
            visibility = Visibility(scid, site, parse_time(aos), parse_time(los), contact_type)
        except ValueError as exc:
            raise ScenarioError(f"visibility line {number} is not valid") from exc
        if visibility.los <= visibility.aos:
            raise ScenarioError(f"visibility line {number}: los is not after aos")
        rows.append(visibility)
    return rows
