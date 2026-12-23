"""Dynamic-list payloads (design.md §5.2, §5.3, §6.1; event-catalog.md §2.1).

- ``mission-planning.activity.add.v1``: Mission Planning adds one activity at the end of a
  spacecraft's list; ``activity_id`` is the idempotency key (BD-53).
- ``passplan.dynamic-list.update.v1``: the complete list after every change (BD-51).
- ``passplan.activity.complete.v1`` (passplan-executive) and
  ``passplan-administrator.activity.remove.v1`` (passplan-administrator): what became of a
  dynamic activity (BD-72, BD-73, BD-103).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from contracts.catalog import Arguments
from contracts.fields import ContactId, Id, Timestamp
from contracts.payload import Payload

Source = Literal["mission-planning", "operator"]
ChangeKind = Literal["add", "remove", "move", "complete"]

REASON_MAX_LENGTH = 500


class ActivityAdd(Payload):
    """``mission-planning.activity.add.v1``. The envelope's ``time`` is when it was added."""

    scid: Id
    activity_id: Id
    procedure_id: Id
    arguments: Arguments = Field(default_factory=dict)


class ActivityComplete(Payload):
    """``passplan.activity.complete.v1``: a dynamic activity's task passed (BD-72)."""

    scid: Id
    activity_id: Id
    procedure_id: Id
    contact_id: ContactId
    task_id: Id


class ActivityRemove(Payload):
    """``passplan-administrator.activity.remove.v1``: an operator removed an activity (BD-73,
    REQ-105)."""

    scid: Id
    activity_id: Id
    procedure_id: Id
    actor: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)


class ListedActivity(Payload):
    """One activity on a dynamic list."""

    activity_id: Id
    procedure_id: Id
    arguments: Arguments
    added_at: Timestamp
    """Simulated time it was added (BD-54)."""
    source: Source


class ListChange(Payload):
    """The change that produced a list version."""

    kind: ChangeKind
    activity_id: Id


class DynamicListUpdate(Payload):
    """``passplan.dynamic-list.update.v1``: the complete list, in priority order.

    ``change`` and ``changed_by`` are always set in events. ``GET .../dynamic-list`` of a
    spacecraft that has no list yet returns ``list_version`` 0 without them.
    """

    scid: Id
    list_version: int = Field(ge=0)
    activities: list[ListedActivity]
    change: ListChange | None = None
    changed_by: str | None = Field(default=None, min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)
