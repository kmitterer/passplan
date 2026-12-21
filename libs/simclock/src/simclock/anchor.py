"""The clock anchor and its arithmetic (design.md §3, ADR 0005)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class Anchor:
    """Simulated time is ``sim_epoch + (wall - wall_anchor) * speed``, frozen while paused.

    ``sim_epoch`` is simulated time; ``wall_anchor`` is real time. Both are timezone-aware.
    """

    sim_epoch: datetime
    wall_anchor: datetime
    speed: float
    paused: bool
    clock_version: int

    def __post_init__(self) -> None:
        if self.sim_epoch.tzinfo is None or self.wall_anchor.tzinfo is None:
            raise ValueError("anchor times must be timezone-aware")
        if self.speed <= 0:
            raise ValueError("speed must be positive")

    def sim_at(self, wall: datetime) -> datetime:
        """Simulated time at real time ``wall``."""
        if self.paused:
            return self.sim_epoch
        return self.sim_epoch + (wall - self.wall_anchor) * self.speed

    def wall_at(self, sim: datetime) -> datetime | None:
        """Real time at which simulated time reaches ``sim``; ``None`` while paused."""
        if self.paused:
            return None
        return self.wall_anchor + (sim - self.sim_epoch) / self.speed

    def wall_delay(self, sim: datetime, wall_now: datetime) -> float | None:
        """Real seconds from ``wall_now`` until simulated time ``sim``; ``None`` while paused.

        Zero or negative when ``sim`` has already passed.
        """
        if self.paused:
            return None
        return (sim - self.sim_at(wall_now)).total_seconds() / self.speed

    def reanchor(
        self,
        wall_now: datetime,
        *,
        speed: float | None = None,
        paused: bool | None = None,
    ) -> Anchor:
        """A new anchor at the current simulated time, with the next ``clock_version``.

        Time continues from where it is: only the rate (or the pause) changes.
        """
        return replace(
            self,
            sim_epoch=self.sim_at(wall_now),
            wall_anchor=wall_now,
            speed=self.speed if speed is None else speed,
            paused=self.paused if paused is None else paused,
            clock_version=self.clock_version + 1,
        )


def sim_seconds(delta: timedelta) -> float:
    """A simulated duration in seconds."""
    return delta.total_seconds()
