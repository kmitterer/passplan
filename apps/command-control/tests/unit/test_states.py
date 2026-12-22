"""``TaskExecutionStates``: one test per transition of the model, and the refused ones."""

from __future__ import annotations

import pytest
from command_control.states import (
    TRANSITIONS,
    Guards,
    InvalidTransitionError,
    Machine,
    Status,
    Trigger,
)

LAST = Guards(last_step=True)
RECOVERABLE = Guards(recoverable=True)
PROMPT = Guards(prompt_defined=True)


def machine(status: Status) -> Machine:
    return Machine(status=status)


def test_table_has_the_models_transitions() -> None:
    assert [t.name for t in TRANSITIONS] == [
        "loaded",
        "unavailable",
        "cancelledEarly",
        "nextStep",
        "recover",
        "prompt",
        "lastStepVerified",
        "failed",
        "cancelledRunning",
    ]


def test_loaded() -> None:
    m = machine(Status.REQUESTED)
    assert m.fire(Trigger.SCRIPT_LOAD) == "loaded"
    assert m.status is Status.EXECUTING


def test_unavailable() -> None:
    m = machine(Status.REQUESTED)
    assert m.fire(Trigger.SCRIPT_FAIL) == "unavailable"
    assert m.status is Status.FAIL


def test_cancelled_early() -> None:
    m = machine(Status.REQUESTED)
    assert m.fire(Trigger.TASK_CANCEL) == "cancelledEarly"
    assert m.status is Status.CANCELLED


def test_next_step() -> None:
    m = machine(Status.EXECUTING)
    assert m.fire(Trigger.STEP_VERIFY) == "nextStep"
    assert m.status is Status.EXECUTING


def test_recover() -> None:
    m = machine(Status.EXECUTING)
    assert m.fire(Trigger.STEP_FAIL, RECOVERABLE) == "recover"
    assert m.status is Status.EXECUTING


def test_prompt() -> None:
    m = machine(Status.EXECUTING)
    assert m.fire(Trigger.STEP_FAIL, PROMPT) == "prompt"
    assert m.status is Status.PROMPTING


@pytest.mark.parametrize("source", [Status.EXECUTING, Status.PROMPTING])
def test_last_step_verified(source: Status) -> None:
    m = machine(source)
    assert m.fire(Trigger.STEP_VERIFY, LAST) == "lastStepVerified"
    assert m.status is Status.PASS


@pytest.mark.parametrize("source", [Status.EXECUTING, Status.PROMPTING])
def test_failed(source: Status) -> None:
    m = machine(source)
    assert m.fire(Trigger.STEP_FAIL) == "failed"
    assert m.status is Status.FAIL


@pytest.mark.parametrize("source", [Status.EXECUTING, Status.PROMPTING])
def test_cancelled_running(source: Status) -> None:
    m = machine(source)
    assert m.fire(Trigger.TASK_CANCEL) == "cancelledRunning"
    assert m.status is Status.CANCELLED


@pytest.mark.parametrize(
    ("source", "trigger", "guards"),
    [
        (Status.REQUESTED, Trigger.STEP_VERIFY, Guards()),
        (Status.REQUESTED, Trigger.STEP_FAIL, Guards()),
        (Status.EXECUTING, Trigger.SCRIPT_LOAD, Guards()),
        (Status.EXECUTING, Trigger.SCRIPT_FAIL, Guards()),
        (Status.PROMPTING, Trigger.STEP_VERIFY, Guards()),  # nextStep is from executing only
        (Status.PROMPTING, Trigger.STEP_FAIL, RECOVERABLE),  # recover likewise
        (Status.PROMPTING, Trigger.STEP_FAIL, PROMPT),  # and prompt
        *[(final, t, Guards()) for final in (Status.PASS, Status.FAIL) for t in Trigger],
        *[(Status.CANCELLED, t, LAST) for t in Trigger],
    ],
)
def test_refused(source: Status, trigger: Trigger, guards: Guards) -> None:
    m = machine(source)
    with pytest.raises(InvalidTransitionError):
        m.fire(trigger, guards)
    assert m.status is source
    assert m.history == []


def test_api_state() -> None:
    assert Status.REQUESTED.api_state == "requested"
    assert Status.EXECUTING.api_state == "running"
    assert Status.PROMPTING.api_state == "prompting"
    assert {s.api_state for s in (Status.PASS, Status.FAIL, Status.CANCELLED)} == {"complete"}
