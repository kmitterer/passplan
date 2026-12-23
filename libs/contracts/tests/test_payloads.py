"""Payload models of increment 2 against the catalog (design.md §5.2, §6.1)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from contracts import (
    ActivityAdd,
    ActivityComplete,
    ActivityRemove,
    CloudEvent,
    ContactScheduleUpdate,
    DynamicListUpdate,
    LoadContact,
    LoadFile,
    ProcedureRetire,
    ProcedureUpdate,
    TemplateRetire,
    TemplateUpdate,
    events,
)
from contracts.constraints import Constraint, ConstraintError, parse_constraint
from contracts.payload import Payload
from pydantic import ValidationError

REV = "a" * 64
T0 = datetime(2027, 1, 4, tzinfo=UTC)

PROCEDURE: dict[str, Any] = {
    "procedure_id": "tx-on",
    "version": 1,
    "revision": REV,
    "description": "Turn on the transmitter",
    "scope": "spacecraft",
    "arguments": [],
    "constraints": ["battery_soc >= 20"],
    "expected_duration_s": 20,
    "hazardous": False,
}
TEMPLATE: dict[str, Any] = {
    "contact_type": "nominal",
    "version": 1,
    "revision": REV,
    "description": "Nominal contact",
    "activities": [
        {
            "activity_id": "gep-check",
            "procedure_id": "gep-check",
            "arguments": {},
            "earliest_start": {"ref": "aos", "offset_s": -30},
        }
    ],
    "dynamic_window": {
        "start": {"ref": "aos", "offset_s": 60},
        "end": {"ref": "los", "offset_s": -60},
    },
}
LIST: dict[str, Any] = {
    "scid": "101",
    "list_version": 3,
    "activities": [
        {
            "activity_id": "spc-load-101-2027-01-05",
            "procedure_id": "spc-load",
            "arguments": {"loadfile": "/data/loads/101/2027-01-05.json", "schedule_version": 2},
            "added_at": "2027-01-04T12:00:00.000Z",
            "source": "mission-planning",
        }
    ],
    "change": {"kind": "add", "activity_id": "spc-load-101-2027-01-05"},
    "changed_by": "mission-planning",
}
SCHEDULE: dict[str, Any] = {
    "scid": "101",
    "schedule_version": 1,
    "horizon": {"start": "2027-01-04T00:00:00.000Z", "end": "2027-01-05T00:00:00.000Z"},
    "contacts": [
        {
            "contact_id": "c-0000010100000001",
            "antenna": "SVB-1",
            "aos": "2027-01-04T00:10:00.000Z",
            "los": "2027-01-04T00:18:00.000Z",
            "contact_type": "nominal",
        }
    ],
}

CASES: list[tuple[type[Payload], dict[str, Any]]] = [
    (ProcedureUpdate, PROCEDURE),
    (ProcedureRetire, {"procedure_id": "tx-on", "version": 1, "revision": REV}),
    (TemplateUpdate, TEMPLATE),
    (TemplateRetire, {"contact_type": "nominal", "version": 2, "revision": REV}),
    (DynamicListUpdate, LIST),
    (
        ActivityAdd,
        {"scid": "101", "activity_id": "a-1", "procedure_id": "set-heater", "arguments": {}},
    ),
    (
        ActivityComplete,
        {
            "scid": "101",
            "activity_id": "a-1",
            "procedure_id": "p",
            "contact_id": "c-0000010100000001",
            "task_id": "t-1",
        },
    ),
    (
        ActivityRemove,
        {"scid": "101", "activity_id": "a-1", "procedure_id": "p", "actor": "alice"},
    ),
    (ContactScheduleUpdate, SCHEDULE),
]


@pytest.mark.parametrize(("model", "wire"), CASES, ids=lambda c: getattr(c, "__name__", ""))
def test_round_trip(model: type[Payload], wire: dict[str, Any]) -> None:
    built = model.from_wire(wire)
    again = model.from_wire(built.to_wire())
    assert again == built


@pytest.mark.parametrize(("model", "wire"), CASES, ids=lambda c: getattr(c, "__name__", ""))
def test_unknown_fields_ignored_on_read_refused_on_build(
    model: type[Payload], wire: dict[str, Any]
) -> None:
    assert model.from_wire(wire | {"added_later": 1}) == model.from_wire(wire)
    with pytest.raises(ValidationError):
        model.model_validate(wire | {"added_later": 1})


def test_every_payload_model_is_registered_for_its_type() -> None:
    for event_type, model in events.PAYLOAD_MODELS.items():
        assert event_type in events.EVENT_TOPICS
        assert issubclass(model, Payload)
    assert events.PAYLOAD_MODELS[events.DYNAMIC_LIST_UPDATE] is DynamicListUpdate


def test_argument_values_keep_their_type() -> None:
    added = ActivityAdd.from_wire(
        {
            "scid": "101",
            "activity_id": "a",
            "procedure_id": "p",
            "arguments": {"s": "1", "i": 1, "f": 1.5, "b": True},
        }
    )
    assert added.arguments == {"s": "1", "i": 1, "f": 1.5, "b": True}
    assert type(added.arguments["s"]) is str
    assert type(added.arguments["b"]) is bool
    assert added.to_wire()["arguments"] == {"s": "1", "i": 1, "f": 1.5, "b": True}


@pytest.mark.parametrize("bad", [{"x": [1]}, {"x": {"y": 1}}, {"x": None}, {"bad key": 1}])
def test_argument_values_are_scalars_with_id_keys(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ActivityAdd(scid="101", activity_id="a", procedure_id="p", arguments=bad)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("revision", "abc"),
        ("scope", "both"),
        ("version", 0),
        ("expected_duration_s", -1),
        ("procedure_id", "has space"),
        ("procedure_id", "Tx-On"),
    ],
)
def test_procedure_fields_are_checked(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        ProcedureUpdate.model_validate(PROCEDURE | {field: value})


@pytest.mark.parametrize(
    "contact_type", ["Nominal", "has space", "x" * 65, "under_score", "dot.ted", "9x", "-x"]
)
def test_contact_type_is_lowercase(contact_type: str) -> None:
    with pytest.raises(ValidationError):
        TemplateUpdate.model_validate(TEMPLATE | {"contact_type": contact_type})


def test_template_time_ref_is_aos_or_los() -> None:
    bad = TEMPLATE | {
        "dynamic_window": {
            "start": {"ref": "now", "offset_s": 0},
            "end": {"ref": "los", "offset_s": 0},
        }
    }
    with pytest.raises(ValidationError):
        TemplateUpdate.model_validate(bad)


def test_optional_fields_are_left_out() -> None:
    empty = DynamicListUpdate(scid="101", list_version=0, activities=[])
    assert empty.to_wire() == {"scid": "101", "list_version": 0, "activities": []}
    removed = ActivityRemove(scid="101", activity_id="a", procedure_id="p", actor="alice")
    assert "reason" not in removed.to_wire()


def test_contact_los_after_aos() -> None:
    contact = SCHEDULE["contacts"][0] | {"los": "2027-01-04T00:10:00.000Z"}
    with pytest.raises(ValidationError):
        ContactScheduleUpdate.model_validate(SCHEDULE | {"contacts": [contact]})


def test_list_update_in_an_envelope() -> None:
    payload = DynamicListUpdate.from_wire(LIST)
    event = CloudEvent.build(
        type=events.DYNAMIC_LIST_UPDATE,
        source="passplan-administrator",
        time=T0,
        subject="101",
        data=payload,
    )
    read = CloudEvent.from_bytes(event.to_bytes())
    assert read.data_as(DynamicListUpdate) == payload
    assert read.data["activities"][0]["added_at"] == "2027-01-04T12:00:00.000Z"


def test_load_file() -> None:
    load = LoadFile(
        scid="101",
        load_date=date(2027, 1, 5),
        schedule_version=2,
        contacts=[
            LoadContact(
                contact_id="c-0000010100000003",
                antenna="SVB-1",
                aos=T0,
                los=T0.replace(minute=8),
            )
        ],
    )
    assert load.to_wire()["load_date"] == "2027-01-05"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("battery_soc >= 20", Constraint("battery_soc", ">=", 20)),
        ("storage_used_pct > 0", Constraint("storage_used_pct", ">", 0)),
        ("temp<-1.5", Constraint("temp", "<", -1.5)),
        ("tx_state == 'on'", Constraint("tx_state", "==", "on")),
        ('mode != "safe"', Constraint("mode", "!=", "safe")),
        ("heater.on == true", Constraint("heater.on", "==", True)),
        ("x <= 1e3", Constraint("x", "<=", 1000.0)),
    ],
)
def test_constraints_parse(text: str, expected: Constraint) -> None:
    assert parse_constraint(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "battery_soc",
        "battery_soc >= ",
        "battery_soc => 20",
        "1 >= battery_soc",
        "battery_soc >= 20 and x > 1",
        "__import__('os').system('x') == 1",
        "mode > 'a'",
        "flag < true",
        "name == unquoted",
    ],
)
def test_bad_constraints_are_refused(text: str) -> None:
    with pytest.raises(ConstraintError):
        parse_constraint(text)
