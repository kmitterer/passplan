"""Increment 5 payloads: prompt notice, stall, recover and the forecast (event-catalog.md
§2.3, §2.4)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from contracts import (
    ForecastActivity,
    ForecastContact,
    ForecastUpdate,
    TaskPromptNotice,
    TaskRecover,
    TaskStall,
    events,
    topics,
)
from pydantic import ValidationError

IDS = {"scid": "101", "task_id": "t-1", "execution_id": "e-1"}
T = datetime(2027, 1, 4, tzinfo=UTC)


def test_prompt_notice_leaves_out_failed_step_unless_set() -> None:
    wire = TaskPromptNotice(**IDS, prompt_id="p-1", text="Retry?").to_wire()
    assert wire == IDS | {"prompt_id": "p-1", "text": "Retry?"}


def test_stall_names_what_the_task_waits_for() -> None:
    stall = TaskStall(**IDS, since=T, waiting_for="advance")
    assert stall.to_wire()["since"] == "2027-01-04T00:00:00.000Z"
    with pytest.raises(ValidationError):
        TaskStall(**IDS, since=T, waiting_for="prompt")  # type: ignore[arg-type]


def test_recover_carries_the_stall_since() -> None:
    assert TaskRecover(**IDS, since=T).to_wire() == IDS | {"since": "2027-01-04T00:00:00.000Z"}


def test_forecast_round_trips_and_leaves_out_unset_fields() -> None:
    forecast = ForecastUpdate(
        scid="101",
        computed_at=T,
        schedule_version=3,
        contacts=[
            ForecastContact(
                contact_id="c-0000010100000001",
                contact_execution_id="ce-1",
                state="scheduled",
                aos=T,
                los=T,
                activities=[
                    ForecastActivity(
                        activity_id="tx-on",
                        kind="template",
                        procedure_id="tx-on",
                        projected_start=T,
                        projected_end=T,
                    ),
                    ForecastActivity(
                        activity_id="burn",
                        kind="template",
                        procedure_id="thruster-burn",
                        reason="approval-missing",
                        hazardous=True,
                        approval="required",
                    ),
                ],
            )
        ],
    )
    wire = forecast.to_wire()
    assert "list_version" not in wire
    assert "reason" not in wire["contacts"][0]["activities"][0]
    assert ForecastUpdate.from_wire(wire | {"later": True}) == forecast


def test_new_events_are_registered_on_their_topics() -> None:
    assert events.PAYLOAD_MODELS[events.TASK_PROMPT] is TaskPromptNotice
    assert events.PAYLOAD_MODELS[events.TASK_STALL] is TaskStall
    assert events.PAYLOAD_MODELS[events.TASK_RECOVER] is TaskRecover
    assert events.PAYLOAD_MODELS[events.FORECAST_UPDATE] is ForecastUpdate
    # REQ-056: the forecast has a topic of its own, apart from as-run results.
    assert events.topic_for(events.FORECAST_UPDATE) == topics.FORECAST.name
    as_run = {
        events.topic_for(t)
        for t in (events.TASK_COMPLETE, events.CONTACT_COMPLETE, events.ACTIVITY_COMPLETE)
    }
    assert topics.FORECAST.name not in as_run
