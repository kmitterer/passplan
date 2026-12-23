"""Increment 6 payloads: hold and resume, approval and contact requests, operator-action
records (event-catalog.md §2.4, §2.5)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from contracts import (
    ApprovalRequest,
    ContactHoldNotice,
    ContactRequest,
    ContactResumeNotice,
    OperatorActionRecord,
    TaskComplete,
    events,
    topics,
)
from pydantic import ValidationError

REF = {"scid": "101", "contact_execution_id": "ce-1", "contact_id": "c-0000010100000001"}
T = datetime(2027, 1, 4, tzinfo=UTC)


def test_hold_and_resume_carry_the_actor() -> None:
    assert ContactHoldNotice(**REF, actor="op-1").to_wire() == REF | {"actor": "op-1"}
    assert ContactResumeNotice(**REF, actor="op-1").to_wire() == REF | {"actor": "op-1"}
    with pytest.raises(ValidationError):
        ContactHoldNotice(**REF, actor="")


def test_approval_request_has_its_deadline() -> None:
    wire = ApprovalRequest(
        **REF, approval_id="ap-1", activity_id="burn", procedure_id="thruster-burn", deadline=T
    ).to_wire()
    assert wire["deadline"] == "2027-01-04T00:00:00.000Z"
    assert wire["approval_id"] == "ap-1"


def test_contact_request_has_a_window() -> None:
    wire = ContactRequest(scid="101", reason="load at risk", window_start=T, window_end=T)
    assert set(wire.to_wire()) == {"scid", "reason", "window_start", "window_end"}


def test_operator_action_record_leaves_out_what_does_not_apply() -> None:
    record = OperatorActionRecord(
        scid="101", action="passplan.pause", actor="lead-1", role="ops-lead", selection_id="s-1"
    )
    assert record.to_wire() == {
        "scid": "101",
        "action": "passplan.pause",
        "actor": "lead-1",
        "role": "ops-lead",
        "selection_id": "s-1",
    }
    with pytest.raises(ValidationError):
        OperatorActionRecord(scid="101", action="other", actor="a", role="operator")  # type: ignore[arg-type]


def test_task_complete_counts_executions() -> None:
    with pytest.raises(ValidationError):
        TaskComplete(
            **REF,
            task_id="t-1",
            activity_id="a",
            kind="template",
            result="pass",
            reason="r",
            executions=-1,
        )


def test_increment_6_events_are_registered_on_their_topics() -> None:
    for event_type, model, topic in (
        (events.CONTACT_HOLD, ContactHoldNotice, topics.PASSPLAN_CONTACT.name),
        (events.CONTACT_RESUME, ContactResumeNotice, topics.PASSPLAN_CONTACT.name),
        (events.APPROVAL_REQUEST, ApprovalRequest, topics.PASSPLAN_CONTACT.name),
        (events.CONTACT_REQUEST, ContactRequest, topics.CONTACT_REQUEST.name),
        (events.OPERATOR_ACTION_RECORD, OperatorActionRecord, topics.OPERATOR_ACTION.name),
    ):
        assert events.PAYLOAD_MODELS[event_type] is model
        assert events.topic_for(event_type) == topic
