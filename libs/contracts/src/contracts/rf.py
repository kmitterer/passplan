"""The emulated RF path, internal to the emulators (design.md §2.2, §6.3 to §6.5).

::

    command-control --telecommand--> command-control.uplink.v1
        ground (link up) ----------> ground.space-uplink.v1 --> spacecraft
    spacecraft --telemetry frame--> spacecraft.space-downlink.v1
        ground (link up) ----------> ground.downlink.v1 (+ contact_id, antenna) --> command-control

Every event is keyed by SCID. A frame's envelope ``time`` is the simulated time it was
sampled; ground keeps it when it forwards the frame.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from contracts.constraints import NAME_PATTERN
from contracts.fields import ContactId, Id
from contracts.payload import Payload

COMMAND_PATTERN = r"^[A-Z][A-Z0-9_]{0,31}$"
CommandName = Annotated[str, StringConstraints(pattern=COMMAND_PATTERN)]
"""A telecommand mnemonic such as ``TX_ON``."""

TelemetryName = Annotated[str, StringConstraints(pattern=NAME_PATTERN)]
"""A telemetry value's name, as the constraint grammar reads it (design.md §4.4)."""

TelemetryValue = StrictBool | StrictInt | StrictFloat | StrictStr
"""A telemetry value: a boolean, a number or a string."""

AckResult = Literal["accepted", "rejected"]

REASON_MAX_LENGTH = 200


class Telecommand(Payload):
    """``command-control.uplink.send.v1`` and, unchanged, ``ground.space-uplink.send.v1``."""

    scid: Id
    command_id: Id
    command: CommandName
    params: dict[Id, JsonValue] = Field(default_factory=dict)
    execution_id: Id


class CommandAck(Payload):
    """A spacecraft's answer to one telecommand, carried in its next frame."""

    command_id: Id
    result: AckResult
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)


class TelemetryFrame(Payload):
    """``spacecraft.space-downlink.send.v1``: every telemetry value and the acks due."""

    scid: Id
    frame_seq: int = Field(ge=0)
    values: dict[TelemetryName, TelemetryValue]
    acks: list[CommandAck] = Field(default_factory=list)


class DownlinkFrame(TelemetryFrame):
    """``ground.downlink.send.v1``: a frame received during a contact, with its contact."""

    contact_id: ContactId
    antenna: Id
