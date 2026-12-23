"""passplan-executive's contact, task-result and alert payloads (event-catalog.md §2.3, §2.4)."""

from __future__ import annotations

import pytest
from contracts import (
    ActivityGrade,
    AlertRaise,
    ContactComplete,
    ContactReject,
    ContactStart,
    ScheduledContact,
    TaskComplete,
    events,
)
from contracts.fields import is_valid_contact_id
from pydantic import ValidationError

REF = {"scid": "101", "contact_execution_id": "ce-1", "contact_id": "c-0000010100000001"}


def test_reject_for_overlap_names_both_contacts() -> None:
    reject = ContactReject(**REF, reason="overlap", overlapped_contact_id="c-0000010100000000")
    assert reject.to_wire() == REF | {
        "reason": "overlap",
        "overlapped_contact_id": "c-0000010100000000",
    }


def test_reject_for_missing_template_leaves_out_the_overlapped_contact() -> None:
    wire = ContactReject(**REF, reason="template-missing").to_wire()
    assert "overlapped_contact_id" not in wire


@pytest.mark.parametrize(
    ("reason", "overlapped"), [("overlap", None), ("template-missing", "c-0000010100000000")]
)
def test_reject_names_the_overlapped_contact_for_an_overlap_only(
    reason: str, overlapped: str | None
) -> None:
    with pytest.raises(ValidationError):
        ContactReject(**REF, reason=reason, overlapped_contact_id=overlapped)  # type: ignore[arg-type]


def test_reject_refuses_an_unknown_reason() -> None:
    with pytest.raises(ValidationError):
        ContactReject(**REF, reason="other")  # type: ignore[arg-type]


def test_start_carries_the_ids_only() -> None:
    assert ContactStart(**REF).to_wire() == REF


def test_complete_lists_every_activity() -> None:
    complete = ContactComplete(
        **REF,
        result="fail",
        reason="tx-off cancelled",
        activities=[
            ActivityGrade(activity_id="tx-on", result="pass"),
            ActivityGrade(activity_id="tx-off", result="cancelled", reason="no longer fits"),
        ],
    )
    wire = complete.to_wire()
    assert wire["activities"][0] == {"activity_id": "tx-on", "result": "pass"}
    assert ContactComplete.from_wire(wire | {"extra": 1}) == complete


def test_complete_refuses_an_unknown_result() -> None:
    with pytest.raises(ValidationError):
        ContactComplete(**REF, result="cancelled", reason="", activities=[])  # type: ignore[arg-type]


def test_task_complete_leaves_out_failed_step_unless_set() -> None:
    done = TaskComplete(
        scid="101",
        task_id="t-1",
        activity_id="tx-on",
        kind="template",
        contact_id="c-0000010100000001",
        contact_execution_id="ce-1",
        result="pass",
        reason="completed 2 steps",
        executions=1,
    )
    assert "failed_step" not in done.to_wire()


def test_alert_refuses_an_unknown_code() -> None:
    with pytest.raises(ValidationError):
        AlertRaise(scid="101", alert_id="a", code="other", severity="warning", message="m")  # type: ignore[arg-type]


def test_executive_outputs_are_registered() -> None:
    for event_type, model in (
        (events.CONTACT_REJECT, ContactReject),
        (events.CONTACT_START, ContactStart),
        (events.CONTACT_COMPLETE, ContactComplete),
        (events.TASK_COMPLETE, TaskComplete),
        (events.ALERT_RAISE, AlertRaise),
    ):
        assert events.PAYLOAD_MODELS[event_type] is model


@pytest.mark.req("REQ-065")
@pytest.mark.parametrize(
    "contact_id",
    [
        "C-101-0001",  # the form before increment 8
        "c-3F9A0C71D24BE856",
        "c-3f9a0c71d24be85",
        "c-3f9a0c71d24be8567",
        "3f9a0c71d24be856",
    ],
)
def test_a_contact_id_is_c_and_16_lowercase_hex(contact_id: str) -> None:
    assert not is_valid_contact_id(contact_id)
    with pytest.raises(ValidationError):
        ContactStart(**REF | {"contact_id": contact_id})
    scheduled = {
        "contact_id": contact_id,
        "antenna": "SVB-1",
        "aos": "2027-01-04T00:00:00.000Z",
        "los": "2027-01-04T00:10:00.000Z",
        "contact_type": "nominal",
    }
    with pytest.raises(ValidationError):
        ScheduledContact.model_validate(scheduled)
    assert is_valid_contact_id("c-3f9a0c71d24be856")
    ScheduledContact.model_validate(scheduled | {"contact_id": "c-3f9a0c71d24be856"})
