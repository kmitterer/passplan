"""One emulated vehicle: its telemetry, commands and frames (design.md §6.4).

Pure: no I/O, simulated time is passed in. The state holds for the simulated time
``as_of``; :meth:`Vehicle.run_until` works out what happened since, in time order: timed
command effects, storage growth or dump, and the frames due. A frame's time is the
simulated time it was sampled.

A dump (design.md §6.6) drains storage while the transmitter is on and ends when storage
reaches 0, with a frame at that moment so the 0 is seen, or when the transmitter goes off;
a ``DUMP`` received while the transmitter is off ends at once. Storage grows whenever no
dump is active.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from contracts import CommandAck, Telecommand, TelemetryFrame, TelemetryValue
from contracts.fields import format_time, parse_time

FRAME_PERIOD_S = 2.0
STORAGE_GROWTH_PER_S = 0.0005
DUMP_RATE_PER_S = 1.0
STORAGE_MAX = 100.0
EMPTY = 1e-6
"""Storage at or below this (percent) counts as 0: the dump is over."""
BURN_BATTERY_COST = 10

INITIAL_VALUES: dict[str, TelemetryValue] = {
    "tx_state": "off",
    "battery_soc": 80,
    "storage_used_pct": 40.0,
    "schedule_version": 0,
    "heater_state": "off",
    "safe_mode": False,
    "temperature_c": 20,
    "command_count": 0,
    "burn_complete": False,
}
"""A new vehicle's telemetry. ``load_date`` appears once a load is stored."""

EFFECT_DELAY_S: dict[str, float] = {
    "TX_ON": 5,
    "TX_OFF": 3,
    "SET_HEATER": 2,
    "LOAD_SPC": 30,
    "THRUSTER_BURN": 60,
}
"""Commands whose effect comes after a delay (simulated seconds)."""

UNKNOWN_COMMAND = "unknown-command"
BAD_PARAMS = "bad-params"


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def check_command(command: str, params: dict[str, Any]) -> str | None:
    """The reason to reject ``command``, or ``None`` if the vehicle accepts it."""
    match command:
        case "NOOP" | "TX_ON" | "TX_OFF" | "DUMP" | "THRUSTER_BURN":
            ok = not params
        case "SET_HEATER":
            ok = set(params) == {"state"} and params["state"] in ("on", "off")
        case "LOAD_SPC":
            ok = (
                set(params) == {"load_date", "schedule_version", "contact_count"}
                and _valid_date(params["load_date"])
                and _is_int(params["schedule_version"])
                and params["schedule_version"] >= 1
                and _is_int(params["contact_count"])
                and params["contact_count"] >= 0
            )
        case _:
            return UNKNOWN_COMMAND
    return None if ok else BAD_PARAMS


@dataclass
class Effect:
    """A command's effect, due at a simulated time."""

    due: datetime
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Frame:
    """A frame to send, with its sampled (simulated) time."""

    time: datetime
    payload: TelemetryFrame


@dataclass
class Vehicle:
    """The state of one spacecraft, as of the simulated time ``as_of``."""

    scid: str
    as_of: datetime
    values: dict[str, TelemetryValue] = field(default_factory=lambda: dict(INITIAL_VALUES))
    effects: dict[str, Effect] = field(default_factory=dict)
    dumping: bool = False
    acks: list[CommandAck] = field(default_factory=list)
    frame_seq: int = 0
    next_frame_at: datetime | None = None
    changed: bool = False
    """Set when something was saved-worthy changed; the owner clears it after saving."""

    # ------------------------------------------------------------------ queries

    @property
    def transmitting(self) -> bool:
        return self.values.get("tx_state") == "on"

    def next_due(self) -> datetime | None:
        """The next simulated time something happens on its own: an effect, a frame or the
        end of a dump."""
        times = [effect.due for effect in self.effects.values()]
        if self.transmitting and self.next_frame_at is not None:
            times.append(self.next_frame_at)
        dump_end = self._dump_end()
        if dump_end is not None:
            times.append(dump_end)
        return min(times) if times else None

    def _dump_end(self) -> datetime | None:
        """When the active dump empties the storage, at the dump rate."""
        storage = self.values.get("storage_used_pct")
        if not (self.dumping and self.transmitting and _is_number(storage)):
            return None
        seconds = max(float(storage), 0.0) / DUMP_RATE_PER_S  # type: ignore[arg-type]
        return self.as_of + timedelta(seconds=seconds)

    def values_at(self, now: datetime) -> dict[str, TelemetryValue]:
        """The telemetry at ``now``, without changing this vehicle."""
        preview = copy.deepcopy(self)
        preview.run_until(now)
        return preview.frame_values()

    def frame_values(self) -> dict[str, TelemetryValue]:
        values = dict(self.values)
        storage = values.get("storage_used_pct")
        if isinstance(storage, float):
            values["storage_used_pct"] = round(storage, 4)
        return values

    # ------------------------------------------------------------------ time

    def run_until(self, now: datetime, *, quiet_until: datetime | None = None) -> list[Frame]:
        """Apply everything due up to ``now``, in time order; return the frames due.

        Frames that fall due before ``quiet_until`` are not made: after a restart, the frames
        missed while the emulator was down are not sent late.
        """
        frames: list[Frame] = []
        while True:
            effect_due = min((e.due for e in self.effects.values()), default=None)
            frame_due = self.next_frame_at if self.transmitting else None
            dump_due = self._dump_end()
            if (
                frame_due is not None
                and quiet_until is not None
                and frame_due < quiet_until
                and (effect_due is None or frame_due < effect_due)
            ):
                self.next_frame_at = quiet_until
                continue
            due = [t for t in (effect_due, frame_due, dump_due) if t is not None and t <= now]
            if not due:
                break
            at = min(due)
            self._integrate(at)
            if dump_due == at and not self.dumping:
                # The dump just ended at 0: a frame now, unless one is due at this moment.
                if frame_due != at and (quiet_until is None or at >= quiet_until):
                    frames.append(self._frame(at))
                continue
            if dump_due == at:
                continue  # rounding left a trace of storage: drain it on the next pass
            if effect_due == at:
                for name in sorted(n for n, e in self.effects.items() if e.due == at):
                    made = self._apply(name, self.effects.pop(name), at)
                    if quiet_until is None or at >= quiet_until:
                        frames.extend(made)
            else:
                frames.append(self._frame(at))
        self._integrate(now)
        return frames

    def _integrate(self, until: datetime) -> None:
        seconds = (until - self.as_of).total_seconds()
        if seconds <= 0:
            return
        if self.dumping and not self.transmitting:
            self.dumping = False  # a dump never outlives the transmitter
        storage = self.values.get("storage_used_pct")
        if _is_number(storage):
            level = float(storage)  # type: ignore[arg-type]
            if self.dumping:
                level -= DUMP_RATE_PER_S * seconds
                if level <= EMPTY:
                    # Empty: the dump ends there, and storage grows for the time left.
                    self.dumping = False
                    level = STORAGE_GROWTH_PER_S * max(0.0, -level / DUMP_RATE_PER_S)
            else:
                level = min(STORAGE_MAX, level + STORAGE_GROWTH_PER_S * seconds)
            self.values["storage_used_pct"] = level
        self.as_of = until

    # ------------------------------------------------------------------ commands

    def receive(
        self, telecommand: Telecommand, now: datetime, *, reject: str | None = None
    ) -> tuple[CommandAck, list[Frame]]:
        """Receive a telecommand at ``now``. Its acknowledgement goes in the next frame, which
        is sent at once while the transmitter is on. ``reject`` (a fault, design.md §6.7)
        rejects it with that reason: no effect, not counted."""
        frames = self.run_until(now)
        params = dict(telecommand.params)
        reason = reject if reject is not None else check_command(telecommand.command, params)
        if reason is None:
            self._accept(telecommand.command, params, now)
            ack = CommandAck(command_id=telecommand.command_id, result="accepted")
        else:
            ack = CommandAck(command_id=telecommand.command_id, result="rejected", reason=reason)
        self.acks.append(ack)
        self.changed = True
        if self.transmitting:
            frames.append(self._frame(now))
        return ack, frames

    def _accept(self, command: str, params: dict[str, Any], now: datetime) -> None:
        count = self.values.get("command_count", 0)
        self.values["command_count"] = (count if _is_int(count) else 0) + 1  # type: ignore[operator]
        if command == "DUMP":
            # Received while the transmitter is off, the dump ends at once.
            self.dumping = self.transmitting
        elif command == "THRUSTER_BURN":
            self.values["burn_complete"] = False
        delay = EFFECT_DELAY_S.get(command)
        if delay is not None:
            # A repeated command restarts its effect.
            self.effects[command] = Effect(now + timedelta(seconds=delay), params)

    def _apply(self, command: str, effect: Effect, at: datetime) -> list[Frame]:
        self.changed = True
        match command:
            case "TX_ON":
                if not self.transmitting:
                    self.values["tx_state"] = "on"
                    self.next_frame_at = at  # frames start at once
            case "TX_OFF":
                if self.transmitting:
                    self.values["tx_state"] = "off"
                    self.dumping = False
                    last = self._frame(at)
                    self.next_frame_at = None
                    return [last]
            case "SET_HEATER":
                self.values["heater_state"] = effect.params["state"]
            case "LOAD_SPC":
                self.values["schedule_version"] = effect.params["schedule_version"]
                self.values["load_date"] = effect.params["load_date"]
            case "THRUSTER_BURN":
                battery = self.values.get("battery_soc", 0)
                if isinstance(battery, int | float) and not isinstance(battery, bool):
                    self.values["battery_soc"] = max(0, battery - BURN_BATTERY_COST)
                self.values["burn_complete"] = True
        return []

    def _frame(self, at: datetime) -> Frame:
        frame = TelemetryFrame(
            scid=self.scid, frame_seq=self.frame_seq, values=self.frame_values(), acks=self.acks
        )
        self.frame_seq += 1
        self.acks = []
        self.next_frame_at = at + timedelta(seconds=FRAME_PERIOD_S)
        self.changed = True
        return Frame(at, frame)

    # ------------------------------------------------------------------ faults

    def set_values(self, overrides: dict[str, TelemetryValue], now: datetime) -> list[Frame]:
        """Set telemetry values (fault injection, TC-15). Returns the frames due before."""
        frames = self.run_until(now)
        self.values.update(overrides)
        self.changed = True
        return frames

    # ------------------------------------------------------------------ persistence

    def to_record(self) -> dict[str, str]:
        """The Redis hash: one JSON value per field."""
        return {
            "scid": json.dumps(self.scid),
            "as_of": json.dumps(format_time(self.as_of)),
            "values": json.dumps(self.values),
            "effects": json.dumps(
                {
                    name: {"due": format_time(e.due), "params": e.params}
                    for name, e in self.effects.items()
                }
            ),
            "dumping": json.dumps(self.dumping),
            "acks": json.dumps([ack.to_wire() for ack in self.acks]),
            "frame_seq": json.dumps(self.frame_seq),
            "next_frame_at": json.dumps(
                None if self.next_frame_at is None else format_time(self.next_frame_at)
            ),
        }

    @classmethod
    def from_record(cls, record: dict[str, str]) -> Vehicle:
        data = {key: json.loads(value) for key, value in record.items()}
        return cls(
            scid=data["scid"],
            as_of=parse_time(data["as_of"]),
            values=data["values"],
            effects={
                name: Effect(parse_time(e["due"]), e["params"])
                for name, e in data["effects"].items()
            },
            dumping=data["dumping"],
            acks=[CommandAck.from_wire(ack) for ack in data["acks"]],
            frame_seq=data["frame_seq"],
            next_frame_at=None
            if data["next_frame_at"] is None
            else parse_time(data["next_frame_at"]),
        )
