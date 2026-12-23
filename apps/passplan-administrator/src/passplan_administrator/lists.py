"""Dynamic-list edit rules, without storage (design.md §5.3, REQ-102 to REQ-105).

A list is the spacecraft's listed activities in priority order. Every function returns the
new order and never changes its argument. Positions are 0-based; a position past the end
means the end.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

ActivityState = Literal["listed", "completed", "removed"]


class NotListedError(LookupError):
    """The activity isn't on the list (404)."""


def insert(order: Sequence[str], activity_id: str, position: int | None = None) -> list[str]:
    """Add ``activity_id`` at ``position`` (default the end)."""
    if activity_id in order:
        raise ValueError("activity already listed")
    result = list(order)
    at = len(result) if position is None else min(max(position, 0), len(result))
    result.insert(at, activity_id)
    return result


def move(order: Sequence[str], activity_id: str, position: int) -> list[str]:
    """Move ``activity_id`` so it ends up at ``position`` (past the end: last)."""
    if activity_id not in order:
        raise NotListedError(activity_id)
    result = [other for other in order if other != activity_id]
    at = min(max(position, 0), len(result))
    result.insert(at, activity_id)
    return result


def drop(order: Sequence[str], activity_id: str) -> list[str]:
    """Take ``activity_id`` off the list."""
    if activity_id not in order:
        raise NotListedError(activity_id)
    return [other for other in order if other != activity_id]


def accepts_addition(state: ActivityState | None) -> bool:
    """Mission Planning's add is applied only for an ID never seen (BD-53)."""
    return state is None
