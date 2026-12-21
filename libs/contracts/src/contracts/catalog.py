"""Catalog payloads: procedures and contact templates (design.md §5.1, §5.2).

passplan-administrator reads them from ``content/`` (YAML) and publishes them as JSON on
``passplan.procedure.v1`` (key: procedure ID) and ``passplan.template.v1`` (key: contact
type). A removed item is retired, then tombstoned.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr, StringConstraints

from contracts.fields import Id
from contracts.payload import Payload

ArgumentValue = StrictStr | StrictBool | StrictInt | StrictFloat
"""An argument's value: a string, a number or a boolean (design.md §5.2)."""

Arguments = dict[Id, ArgumentValue]
"""Arguments as user-defined key/value pairs (BD-32). Keys follow the ID convention."""

Scope = Literal["spacecraft", "ground"]
"""``spacecraft`` runs only between AOS and LOS; ``ground`` anywhere in the window (BD-14)."""

Ref = Literal["aos", "los"]

REVISION_PATTERN = r"^[0-9a-f]{64}$"
Revision = Annotated[str, StringConstraints(pattern=REVISION_PATTERN)]
"""SHA-256 (hex) of an item's YAML and, for a procedure, its script."""

CATALOG_ID_PATTERN = r"^[a-z][a-z0-9-]{0,63}$"
CatalogId = Annotated[str, StringConstraints(pattern=CATALOG_ID_PATTERN)]
"""A procedure ID or contact type: lowercase letters, digits and ``-``, starting with a
letter, at most 64 characters (design.md §5.5)."""
CONTACT_TYPE_PATTERN = CATALOG_ID_PATTERN
ContactType = CatalogId

Version = Annotated[int, Field(ge=1)]


class ProcedureUpdate(Payload):
    """``passplan.procedure.update.v1``: a procedure was added or changed."""

    procedure_id: CatalogId
    version: Version
    revision: Revision
    description: str
    scope: Scope
    arguments: list[Id]
    """Argument names only in v1 (BD-32)."""
    constraints: list[str]
    """Expressions ``<telemetry-name> <op> <literal>`` (design.md §4.4)."""
    expected_duration_s: float = Field(ge=0)
    hazardous: bool


class ProcedureRetire(Payload):
    """``passplan.procedure.retire.v1``: a procedure was removed; a tombstone follows."""

    procedure_id: CatalogId
    version: Version
    revision: Revision


class TimeRef(Payload):
    """A time relative to the contact's AOS or LOS."""

    ref: Ref
    offset_s: float


class TemplateActivity(Payload):
    """One template activity. ``earliest_start`` also sets its phase (BD-48)."""

    activity_id: Id
    procedure_id: Id
    arguments: Arguments
    earliest_start: TimeRef


class DynamicWindow(Payload):
    """When dynamic activities may run (default AOS + 60 s to LOS - 60 s)."""

    start: TimeRef
    end: TimeRef


class TemplateUpdate(Payload):
    """``passplan.template.update.v1``: a contact template was added or changed."""

    contact_type: ContactType
    version: Version
    revision: Revision
    description: str
    activities: list[TemplateActivity]
    dynamic_window: DynamicWindow


class TemplateRetire(Payload):
    """``passplan.template.retire.v1``: a template was removed; a tombstone follows."""

    contact_type: ContactType
    version: Version
    revision: Revision
