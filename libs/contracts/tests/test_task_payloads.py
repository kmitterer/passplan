"""Payload models of increment 3: task events, the RF path, state reports and signals
(design.md §6.3 to §6.5)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from contracts import (
    CloudEvent,
    CommandAck,
    ContactSignal,
    DownlinkFrame,
    SpacecraftStateReport,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    Telecommand,
    TelemetryFrame,
    events,
)
from contracts.constraints import holds, parse_constraint
from contracts.payload import Payload
from pydantic import ValidationError

T0 = datetime(2027, 1, 4, tzinfo=UTC)
IDS = {"scid": "101", "task_id": "t-1", "execution_id": "e-1"}
EXECUTE: dict[str, Any] = IDS | {
    "procedure_id": "set-heater",
    "arguments": {"state": "on"},
    "activity_id": "a-1",
    "kind": "dynamic",
    "contact_execution_id": "ce-1",
}
FRAME: dict[str, Any] = {
    "scid": "101",
    "frame_seq": 7,
    "values": {"tx_state": "on", "battery_soc": 80, "storage_used_pct": 40.5, "safe_mode": False},
    "acks": [{"command_id": "c-1", "result": "rejected", "reason": "unknown-command"}],
}
REPORT: dict[str, Any] = {
    "scid": "101",
    "sampled_at": "2027-01-04T00:10:00.000Z",
    "tx_state": "on",
    "battery_soc": 80,
    "storage_used_pct": 40.5,
    "schedule_version": 0,
    "values": FRAME["values"] | {"schedule_version": 0},
}

CASES: list[tuple[type[Payload], dict[str, Any]]] = [
    (TaskExecute, EXECUTE),
    (TaskCancel, IDS | {"reason": "bound-reached"}),
    (TaskBegin, IDS | {"step_count": 2}),
    (TaskAdvance, IDS | {"step": 1, "step_count": 2}),
    (TaskPrompt, IDS | {"prompt_id": "p-1", "failed_step": 2, "text": "Burn not confirmed"}),
    (TaskFinish, IDS | {"result": "fail", "step": 1, "failed_step": 2, "message": "x"}),
    (
        Telecommand,
        {
            "scid": "101",
            "command_id": "c-1",
            "command": "SET_HEATER",
            "params": {"state": "on"},
            "execution_id": "e-1",
        },
    ),
    (TelemetryFrame, FRAME),
    (DownlinkFrame, FRAME | {"contact_id": "c-0000010100000001", "antenna": "SVB-1"}),
    (SpacecraftStateReport, REPORT),
    (
        ContactSignal,
        {
            "scid": "101",
            "contact_id": "c-0000010100000001",
            "antenna": "SVB-1",
            "time": "2027-01-04T00:10:00.000Z",
        },
    ),
]


@pytest.mark.parametrize(("model", "wire"), CASES, ids=lambda c: getattr(c, "__name__", ""))
def test_round_trip(model: type[Payload], wire: dict[str, Any]) -> None:
    built = model.from_wire(wire)
    assert model.from_wire(built.to_wire()) == built


@pytest.mark.parametrize(("model", "wire"), CASES, ids=lambda c: getattr(c, "__name__", ""))
def test_unknown_fields_ignored_on_read_refused_on_build(
    model: type[Payload], wire: dict[str, Any]
) -> None:
    assert model.from_wire(wire | {"added_later": 1}) == model.from_wire(wire)
    with pytest.raises(ValidationError):
        model.model_validate(wire | {"added_later": 1})


def test_every_new_event_has_a_topic_and_a_model() -> None:
    for event_type in (
        events.TASK_EXECUTE,
        events.TASK_CANCEL,
        events.TASK_BEGIN,
        events.TASK_ADVANCE,
        events.TASK_PROMPT_REQUEST,
        events.TASK_FINISH,
        events.SPACECRAFT_STATE_REPORT,
        events.SIGNAL_ACQUIRE,
        events.SIGNAL_LOSE,
        events.TELECOMMAND_SEND,
        events.TELECOMMAND_FORWARD,
        events.TELEMETRY_SEND,
        events.TELEMETRY_FORWARD,
    ):
        assert event_type in events.EVENT_TOPICS
        assert event_type in events.PAYLOAD_MODELS
    assert events.topic_for(events.TELECOMMAND_SEND) == "command-control.uplink.v1"
    assert events.topic_for(events.TELECOMMAND_FORWARD) == "ground.space-uplink.v1"
    assert events.topic_for(events.TELEMETRY_SEND) == "spacecraft.space-downlink.v1"
    assert events.topic_for(events.TELEMETRY_FORWARD) == "ground.downlink.v1"


@pytest.mark.parametrize(
    ("model", "wire"),
    [
        (TaskExecute, EXECUTE | {"kind": "other"}),
        (TaskExecute, EXECUTE | {"execution_id": "has space"}),
        (TaskExecute, EXECUTE | {"arguments": {"x": [1]}}),
        (TaskBegin, IDS | {"step_count": 0}),
        (TaskAdvance, IDS | {"step": 0, "step_count": 1}),
        (TaskPrompt, IDS | {"prompt_id": "p", "text": "x" * 501}),
        (TaskFinish, IDS | {"result": "unknown", "step": 0, "message": "x"}),
        (TaskFinish, IDS | {"result": "pass", "step": -1, "message": "x"}),
        (TaskFinish, IDS | {"result": "cancelled", "step": 1, "failed_step": 2, "message": "x"}),
        (Telecommand, {"scid": "1", "command_id": "c", "command": "tx_on", "execution_id": "e"}),
        (Telecommand, {"scid": "1", "command_id": "c", "command": "A" * 33, "execution_id": "e"}),
        (TelemetryFrame, FRAME | {"values": {"bad name": 1}}),
        (TelemetryFrame, FRAME | {"values": {"x": [1]}}),
        (CommandAck, {"command_id": "c", "result": "maybe"}),
    ],
)
def test_fields_are_checked(model: type[Payload], wire: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(wire)


def test_optional_fields_are_left_out() -> None:
    finish = TaskFinish(**IDS, result="pass", step=2, message="completed 2 steps")
    assert "failed_step" not in finish.to_wire()
    prompt = TaskPrompt(**IDS, prompt_id="p-1", text="?")
    assert "failed_step" not in prompt.to_wire()
    assert "reason" not in CommandAck(command_id="c", result="accepted").to_wire()


def test_telemetry_values_keep_their_type() -> None:
    frame = TelemetryFrame.from_wire(FRAME)
    assert type(frame.values["battery_soc"]) is int
    assert type(frame.values["storage_used_pct"]) is float
    assert frame.values["safe_mode"] is False


def test_task_event_in_an_envelope_keeps_its_traceparent() -> None:
    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    event = CloudEvent.build(
        type=events.TASK_BEGIN,
        source="command-control",
        time=T0,
        subject="101",
        data=TaskBegin(**IDS, step_count=2),
        traceparent=parent,
    )
    read = CloudEvent.from_bytes(event.to_bytes())
    assert read.traceparent == parent
    assert read.data_as(TaskBegin).step_count == 2


@pytest.mark.parametrize(
    ("text", "value", "expected"),
    [
        ("battery_soc >= 20", 20, True),
        ("battery_soc >= 20", 19.9, False),
        ("battery_soc >= 20", None, False),
        ("battery_soc >= 20", "80", False),
        ("battery_soc >= 20", True, False),
        ("storage_used_pct == 0", 0.0, True),
        ("storage_used_pct > 0", 0.005, True),
        ("tx_state == 'on'", "on", True),
        ("tx_state == 'on'", "off", False),
        ("tx_state != 'on'", "off", True),
        ("tx_state == 'on'", 1, False),
        ("safe_mode == false", False, True),
        ("safe_mode == false", 0, False),
        ("burn_complete != true", False, True),
        ("temperature_c < 50", 49, True),
        ("temperature_c <= 50", 50, True),
        ("temperature_c > 50", 50, False),
        ("schedule_version == 2", 2, True),
    ],
)
def test_constraints_hold(text: str, value: object, expected: bool) -> None:
    assert holds(parse_constraint(text), value) is expected
