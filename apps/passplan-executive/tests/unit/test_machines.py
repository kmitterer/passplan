"""The eight state machines of model/behavior.sysml: one test per transition, and the refused
events (test-cases.md §1)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from passplan_executive import machines as m

MODEL = Path(__file__).resolve().parents[4] / "model" / "behavior.sysml"


def _model_transitions() -> dict[str, list[str]]:
    text = MODEL.read_text(encoding="utf-8")
    found: dict[str, list[str]] = {}
    for match in re.finditer(r"state def (\w+) \{", text):
        start = match.end()
        depth = 1
        i = start
        while depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = re.sub(r"/\*.*?\*/", "", text[start:i], flags=re.S)
        found[match.group(1)] = re.findall(r"\btransition (\w+) first", body)
    return found


@pytest.mark.parametrize("table", m.TABLES, ids=lambda t: t.name)
def test_table_has_the_models_transitions_in_order(table: m.Table) -> None:
    assert [t.name for t in table.transitions] == _model_transitions()[table.name]


# The guards of an activity that may start: operating, automated, approved, checks pass.
GO: dict[str, Any] = {
    "spacecraftOperating": True,
    "contactAutomated": True,
    "listAutomated": True,
    "approved": True,
    "checksPass": True,
}

# (table, transition, from, trigger, guards, to)
CASES: list[tuple[m.Table, str, str, str, dict[str, Any], str]] = [
    # ContactExecutionStates
    (m.CONTACT, "overlap", "scheduled", "ContactReject", {}, "rejected"),
    (m.CONTACT, "removed", "scheduled", "ContactCancel", {}, "cancelled"),
    (m.CONTACT, "opened", "scheduled", "ContactStart", {}, "active.automated"),
    (m.CONTACT, "hold", "active.automated", "ContactHold", {}, "active.held"),
    (m.CONTACT, "resume", "active.held", "ContactResume", {}, "active.automated"),
    (
        m.CONTACT,
        "closeSkipped",
        "active.automated",
        "ContactStop",
        {"pausedWithNoTaskRun": True},
        "complete.skipped",
    ),
    (m.CONTACT, "closePass", "active.held", "ContactStop", {"gradedPass": True}, "complete.pass"),
    (
        m.CONTACT,
        "closeFail",
        "active.automated",
        "ContactStop",
        {"gradedPass": False},
        "complete.fail",
    ),
    # TemplateActivityStates
    (m.TEMPLATE_ACTIVITY, "due", "planned", "ActivityDue", GO, "executing"),
    (
        m.TEMPLATE_ACTIVITY,
        "dueFailsChecks",
        "planned",
        "ActivityDue",
        {**GO, "checksPass": False},
        "complete.cancelled",
    ),
    (
        m.TEMPLATE_ACTIVITY,
        "operatorStart",
        "planned",
        "ActivityStartCommand",
        {**GO, "contactAutomated": False},
        "executing",
    ),
    (m.TEMPLATE_ACTIVITY, "operatorCancel", "planned", "CancelCommand", {}, "complete.cancelled"),
    (
        m.TEMPLATE_ACTIVITY,
        "approvalMissing",
        "planned",
        "ApprovalDeadline",
        {},
        "complete.cancelled",
    ),
    (
        m.TEMPLATE_ACTIVITY,
        "approvalDenied",
        "planned",
        "ApprovalDecision",
        {"granted": False},
        "complete.cancelled",
    ),
    (m.TEMPLATE_ACTIVITY, "unresolved", "planned", "ContactStop", {}, "complete.cancelled"),
    (
        m.TEMPLATE_ACTIVITY,
        "taskPassed",
        "executing",
        "TaskComplete",
        {"result": "pass"},
        "complete.pass",
    ),
    (
        m.TEMPLATE_ACTIVITY,
        "taskFailed",
        "executing",
        "TaskComplete",
        {"result": "fail"},
        "complete.fail",
    ),
    (
        m.TEMPLATE_ACTIVITY,
        "taskCancelled",
        "executing",
        "TaskComplete",
        {"result": "cancelled"},
        "complete.cancelled",
    ),
    # TaskStates
    (m.TASK, "stallStart", "starting.waiting", "Watchdog", {}, "starting.stalled"),
    (m.TASK, "begun", "starting.waiting", "TaskBegin", {}, "running.executing"),
    (m.TASK, "begunAfterStall", "starting.stalled", "TaskBegin", {}, "running.executing"),
    (m.TASK, "notBegun", "starting.waiting", "TaskFinish", {"result": "fail"}, "complete.fail"),
    (m.TASK, "advance", "running.executing", "TaskAdvance", {}, "running.executing"),
    (m.TASK, "watchdog", "running.executing", "Watchdog", {}, "running.stalled"),
    (m.TASK, "recover", "running.stalled", "TaskAdvance", {}, "running.executing"),
    (m.TASK, "prompt", "running.executing", "TaskPrompt", {}, "running.prompting"),
    (m.TASK, "promptAfterStall", "running.stalled", "TaskPrompt", {}, "running.prompting"),
    (m.TASK, "cancelStarting", "starting.stalled", "CancelCommand", {}, "cancelling.waiting"),
    (
        m.TASK,
        "retry",
        "running.prompting",
        "PromptRespond",
        {"choice": "retry", "retryChecksPass": True},
        "retrying.waiting",
    ),
    (
        m.TASK,
        "cancelResponse",
        "running.prompting",
        "PromptRespond",
        {"choice": "cancel"},
        "cancelling.waiting",
    ),
    (m.TASK, "cancelRunning", "running.executing", "CancelCommand", {}, "cancelling.waiting"),
    (m.TASK, "finishPass", "running.stalled", "TaskFinish", {"result": "pass"}, "complete.pass"),
    (m.TASK, "finishFail", "running.prompting", "TaskFinish", {"result": "fail"}, "complete.fail"),
    (m.TASK, "stallRetry", "retrying.waiting", "Watchdog", {}, "retrying.stalled"),
    (
        m.TASK,
        "retryConfirmed",
        "retrying.waiting",
        "TaskFinish",
        {"retryChecksPass": True},
        "starting.waiting",
    ),
    (
        m.TASK,
        "retryConfirmedAfterStall",
        "retrying.stalled",
        "TaskFinish",
        {"retryChecksPass": True},
        "starting.waiting",
    ),
    (
        m.TASK,
        "retryTooLate",
        "retrying.stalled",
        "TaskFinish",
        {"retryChecksPass": False},
        "complete.cancelled",
    ),
    (m.TASK, "cancelRetrying", "retrying.waiting", "CancelCommand", {}, "cancelling.waiting"),
    (m.TASK, "stallCancel", "cancelling.waiting", "Watchdog", {}, "cancelling.stalled"),
    (
        m.TASK,
        "passedBeforeCancel",
        "cancelling.stalled",
        "TaskFinish",
        {"result": "pass"},
        "complete.pass",
    ),
    (
        m.TASK,
        "cancelConfirmed",
        "cancelling.waiting",
        "TaskFinish",
        {"result": "cancelled"},
        "complete.cancelled",
    ),
    (m.TASK, "stopStarting", "starting.waiting", "ContactStop", {}, "complete.cancelled"),
    (m.TASK, "stopRunning", "running.prompting", "ContactStop", {}, "complete.cancelled"),
    (m.TASK, "stopRetrying", "retrying.stalled", "ContactStop", {}, "complete.cancelled"),
    (m.TASK, "stopCancelling", "cancelling.waiting", "ContactStop", {}, "complete.cancelled"),
    # TaskExecutionStates
    (m.TASK_EXECUTION, "loaded", "requested", "ScriptLoad", {}, "running.executing"),
    (m.TASK_EXECUTION, "unavailable", "requested", "ScriptFail", {}, "complete.fail"),
    (m.TASK_EXECUTION, "cancelledEarly", "requested", "TaskCancel", {}, "complete.cancelled"),
    (m.TASK_EXECUTION, "interruptedRequested", "requested", "ExecutorRestart", {}, "complete.fail"),
    (m.TASK_EXECUTION, "nextStep", "running.executing", "StepVerify", {}, "running.executing"),
    (
        m.TASK_EXECUTION,
        "recover",
        "running.executing",
        "StepFail",
        {"recoverable": True},
        "running.executing",
    ),
    (
        m.TASK_EXECUTION,
        "prompt",
        "running.executing",
        "StepFail",
        {"promptDefined": True},
        "running.prompting",
    ),
    (
        m.TASK_EXECUTION,
        "promptWithoutFailure",
        "running.executing",
        "ScriptPrompt",
        {},
        "running.prompting",
    ),
    (
        m.TASK_EXECUTION,
        "lastStepVerified",
        "running.prompting",
        "StepVerify",
        {"lastStep": True},
        "complete.pass",
    ),
    (m.TASK_EXECUTION, "failed", "running.prompting", "StepFail", {}, "complete.fail"),
    (m.TASK_EXECUTION, "endedEarly", "running.executing", "RunEnd", {}, "complete.fail"),
    (m.TASK_EXECUTION, "tooManySteps", "running.executing", "StepOverrun", {}, "complete.fail"),
    (m.TASK_EXECUTION, "scriptError", "running.executing", "ScriptError", {}, "complete.fail"),
    (
        m.TASK_EXECUTION,
        "cancelledRunning",
        "running.executing",
        "TaskCancel",
        {},
        "complete.cancelled",
    ),
    (
        m.TASK_EXECUTION,
        "interruptedRunning",
        "running.prompting",
        "ExecutorRestart",
        {},
        "complete.fail",
    ),
    # DynamicActivityStates
    (m.DYNAMIC_ACTIVITY, "select", "listed", "ActivitySelect", GO, "executing"),
    (
        m.DYNAMIC_ACTIVITY,
        "operatorStart",
        "listed",
        "ActivityStartCommand",
        {**GO, "contactAutomated": False, "listAutomated": False},
        "executing",
    ),
    (m.DYNAMIC_ACTIVITY, "removeListed", "listed", "ActivityDelist", {}, "removed"),
    (m.DYNAMIC_ACTIVITY, "removeWhileExecuting", "executing", "ActivityDelist", {}, "executing"),
    (m.DYNAMIC_ACTIVITY, "passed", "executing", "TaskComplete", {"result": "pass"}, "removed"),
    (m.DYNAMIC_ACTIVITY, "relisted", "executing", "TaskComplete", {"result": "fail"}, "listed"),
    (
        m.DYNAMIC_ACTIVITY,
        "removedAfterTask",
        "executing",
        "TaskComplete",
        {"result": "cancelled", "removalRequested": True},
        "removed",
    ),
    # SpacecraftCommanding
    (m.COMMANDING, "taken", "free", "TaskExecute", {"scopeSpacecraft": True}, "commanded"),
    (m.COMMANDING, "released", "commanded", "TaskFinish", {"sameExecution": True}, "free"),
    # PassplanMode, DynamicListMode
    (m.PASSPLAN_MODE, "pause", "operating", "PassplanPause", {}, "paused"),
    (m.PASSPLAN_MODE, "resume", "paused", "PassplanResume", {}, "operating"),
    (
        m.DYNAMIC_LIST_MODE,
        "toManual",
        "automated",
        "DynamicListModeSet",
        {"manual": True},
        "manual",
    ),
    (m.DYNAMIC_LIST_MODE, "toAutomated", "manual", "DynamicListModeSet", {}, "automated"),
]


@pytest.mark.parametrize("case", CASES, ids=[f"{c[0].name}.{c[1]}" for c in CASES])
def test_transition(case: tuple[m.Table, str, str, str, dict[str, Any], str]) -> None:
    table, name, source, trigger, guards, target = case
    transition, reached = table.fire(source, trigger, **guards)
    assert transition.name == name
    assert reached == target


def test_every_transition_has_a_test() -> None:
    tested = {(c[0].name, c[1]) for c in CASES}
    assert tested == {(t.name, x.name) for t in m.TABLES for x in t.transitions}


# (table, from, trigger, guards): no transition applies.
REFUSED: list[tuple[m.Table, str, str, dict[str, Any]]] = [
    (m.CONTACT, "rejected", "ContactStart", {}),
    (m.CONTACT, "cancelled", "ContactStart", {}),
    (m.CONTACT, "active.automated", "ContactReject", {}),
    (m.CONTACT, "active.automated", "ContactCancel", {}),
    (m.CONTACT, "active.held", "ContactHold", {}),
    (m.CONTACT, "scheduled", "ContactStop", {}),
    (m.CONTACT, "complete.pass", "ContactStop", {}),
    (m.TEMPLATE_ACTIVITY, "planned", "ActivityStartCommand", {**GO, "checksPass": False}),
    # #30: paused, held and unapproved refuse; neither due nor dueFailsChecks applies while
    # paused or held, so the activity stays planned
    (m.TEMPLATE_ACTIVITY, "planned", "ActivityDue", {**GO, "spacecraftOperating": False}),
    (m.TEMPLATE_ACTIVITY, "planned", "ActivityDue", {**GO, "contactAutomated": False}),
    (
        m.TEMPLATE_ACTIVITY,
        "planned",
        "ActivityDue",
        {**GO, "spacecraftOperating": False, "checksPass": False},
    ),
    (
        m.TEMPLATE_ACTIVITY,
        "planned",
        "ActivityDue",
        {**GO, "contactAutomated": False, "approved": False},
    ),
    (m.TEMPLATE_ACTIVITY, "planned", "ActivityStartCommand", {**GO, "spacecraftOperating": False}),
    (m.TEMPLATE_ACTIVITY, "planned", "ActivityStartCommand", {**GO, "approved": False}),
    (m.TEMPLATE_ACTIVITY, "planned", "TaskComplete", {"result": "pass"}),
    (m.TEMPLATE_ACTIVITY, "executing", "ActivityDue", GO),
    (m.TEMPLATE_ACTIVITY, "executing", "ContactStop", {}),
    (m.TEMPLATE_ACTIVITY, "planned", "ApprovalDecision", {"granted": True}),
    (m.TEMPLATE_ACTIVITY, "executing", "ApprovalDeadline", {}),
    (m.TEMPLATE_ACTIVITY, "complete.cancelled", "ActivityDue", GO),
    (m.TASK, "starting.waiting", "TaskFinish", {"result": "pass"}),
    (m.TASK, "starting.waiting", "TaskAdvance", {}),
    (m.TASK, "running.executing", "TaskBegin", {}),
    (m.TASK, "running.executing", "PromptRespond", {"choice": "retry", "retryChecksPass": True}),
    (m.TASK, "running.prompting", "PromptRespond", {"choice": "retry"}),
    (m.TASK, "running.executing", "TaskFinish", {"result": "cancelled"}),
    (m.TASK, "running.prompting", "TaskAdvance", {}),
    (m.TASK, "cancelling.waiting", "CancelCommand", {}),
    (m.TASK, "complete.pass", "ContactStop", {}),
    (m.TASK, "complete.cancelled", "TaskFinish", {"result": "pass"}),
    (m.TASK_EXECUTION, "requested", "StepVerify", {}),
    (m.TASK_EXECUTION, "running.executing", "ScriptLoad", {}),
    (m.TASK_EXECUTION, "running.prompting", "StepFail", {"recoverable": True}),
    (m.TASK_EXECUTION, "complete.pass", "TaskCancel", {}),
    (m.TASK_EXECUTION, "running.prompting", "ScriptPrompt", {}),
    (m.TASK_EXECUTION, "running.prompting", "RunEnd", {}),
    (m.TASK_EXECUTION, "requested", "StepOverrun", {}),
    (m.TASK_EXECUTION, "complete.fail", "ExecutorRestart", {}),
    (m.DYNAMIC_ACTIVITY, "removed", "ActivitySelect", GO),
    (m.DYNAMIC_ACTIVITY, "executing", "ActivitySelect", GO),
    # #30: paused, held, manual and unapproved refuse a selection; paused and unapproved an
    # operator's start
    (m.DYNAMIC_ACTIVITY, "listed", "ActivitySelect", {**GO, "spacecraftOperating": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "ActivitySelect", {**GO, "contactAutomated": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "ActivitySelect", {**GO, "listAutomated": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "ActivitySelect", {**GO, "approved": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "ActivityStartCommand", {**GO, "spacecraftOperating": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "ActivityStartCommand", {**GO, "approved": False}),
    (m.DYNAMIC_ACTIVITY, "listed", "TaskComplete", {"result": "pass"}),
    (m.COMMANDING, "free", "TaskExecute", {"scopeSpacecraft": False}),
    (m.COMMANDING, "commanded", "TaskExecute", {"scopeSpacecraft": True}),
    (m.COMMANDING, "commanded", "TaskFinish", {"sameExecution": False}),
    (m.COMMANDING, "free", "TaskFinish", {"sameExecution": True}),
    (m.PASSPLAN_MODE, "paused", "PassplanPause", {}),
    (m.PASSPLAN_MODE, "operating", "PassplanResume", {}),
    (m.DYNAMIC_LIST_MODE, "automated", "DynamicListModeSet", {"manual": False}),
    (m.DYNAMIC_LIST_MODE, "manual", "DynamicListModeSet", {"manual": True}),
]


@pytest.mark.parametrize(
    ("table", "source", "trigger", "guards"),
    REFUSED,
    ids=[f"{c[0].name}:{c[1]}:{c[2]}" for c in REFUSED],
)
def test_refused(table: m.Table, source: str, trigger: str, guards: dict[str, Any]) -> None:
    with pytest.raises(m.InvalidTransitionError):
        table.fire(source, trigger, **guards)
    assert not table.can_fire(source, trigger, **guards)


@pytest.mark.parametrize("table", m.TABLES, ids=lambda t: t.name)
def test_initial_states(table: m.Table) -> None:
    expected = {
        "ContactExecutionStates": "scheduled",
        "TemplateActivityStates": "planned",
        "TaskStates": "starting.waiting",
        "TaskExecutionStates": "requested",
        "DynamicActivityStates": "listed",
        "SpacecraftCommanding": "free",
        "PassplanMode": "operating",
        "DynamicListMode": "automated",
    }
    assert table.start == expected[table.name]
