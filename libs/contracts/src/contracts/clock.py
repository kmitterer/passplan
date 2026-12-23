"""``sim-clock.clock.set.v1`` payload: the clock anchor (design.md §3, ADR 0005).

Every application computes simulated time from it::

    sim_now = sim_epoch + (wall_now - wall_anchor) * speed      (frozen while paused)
"""

from __future__ import annotations

from pydantic import Field

from contracts.fields import Timestamp
from contracts.payload import Payload

CLOCK_KEY = "clock"
"""Kafka key of every clock event, so the compacted topic keeps only the latest anchor."""

MAX_SPEED = 30.0
"""The highest supported speed (BD-99)."""


class ClockSet(Payload):
    """A clock anchor. ``sim_epoch`` is simulated; ``wall_anchor`` is real time."""

    sim_epoch: Timestamp
    wall_anchor: Timestamp
    speed: float = Field(gt=0, le=MAX_SPEED)
    paused: bool
    clock_version: int = Field(ge=1)
