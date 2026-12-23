"""``TaskExecutionStates``: one test per transition of the model, and the refused ones."""

from __future__ import annotations

import re
from pathlib import Path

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


MODEL = Path(__file__).resolve().parents[4] / "model" / "behavior.sysml"


def test_table_has_the_models_transitions() -> None:
    assert [t.name for t in TRANSITIONS] == [
        "loaded",
        "unavailable",
        "cancelledEarly",
        "interruptedRequested",
        "nextStep",
        "recover",
        "prompt",
        "promptWithoutFailure",
        "lastStepVerified",
        "failed",
        "endedEarly",
        "tooManySteps",
        "scriptError",
        "cancelledRunning",
        "interruptedRunning",
    ]


def test_table_matches_the_model() -> None:
    text = MODEL.read_text(encoding="utf-8")
    start = text.index("state def TaskExecutionStates {")
    body = re.sub(r"/\*.*?\*/", "", text[start : text.index("state def ", start + 1)], flags=re.S)
    found = re.findall(r"\btransition (\w+) first [\w.]+ accept (\w+)", body)
    assert found == [(t.name, t.trigger.value) for t in TRANSITIONS]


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


def test_interrupted_requested() -> None:
    m = machine(Status.REQUESTED)
    assert m.fire(Trigger.EXECUTOR_RESTART) == "interruptedRequested"
    assert m.status is Status.FAIL


def test_prompt_without_failure() -> None:
    m = machine(Status.EXECUTING)
    assert m.fire(Trigger.SCRIPT_PROMPT) == "promptWithoutFailure"
    assert m.status is Status.PROMPTING


@pytest.mark.parametrize(
    ("trigger", "name"),
    [
        (Trigger.RUN_END, "endedEarly"),
        (Trigger.STEP_OVERRUN, "tooManySteps"),
        (Trigger.SCRIPT_ERROR, "scriptError"),
    ],
)
def test_ends_of_a_run_that_fail(trigger: Trigger, name: str) -> None:
    m = machine(Status.EXECUTING)
    assert m.fire(trigger) == name
    assert m.status is Status.FAIL


@pytest.mark.parametrize("source", [Status.EXECUTING, Status.PROMPTING])
def test_interrupted_running(source: Status) -> None:
    m = machine(source)
    assert m.fire(Trigger.EXECUTOR_RESTART) == "interruptedRunning"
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
        # BD-104: these come from executing only
        (Status.REQUESTED, Trigger.SCRIPT_PROMPT, Guards()),
        (Status.PROMPTING, Trigger.SCRIPT_PROMPT, Guards()),
        (Status.REQUESTED, Trigger.RUN_END, Guards()),
        (Status.PROMPTING, Trigger.RUN_END, Guards()),
        (Status.PROMPTING, Trigger.STEP_OVERRUN, Guards()),
        (Status.PROMPTING, Trigger.SCRIPT_ERROR, Guards()),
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
