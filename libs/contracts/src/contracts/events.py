"""Event type names and the topic each one goes on (event-catalog.md §2).

Types are ``producer.item.verb.version``; every event on a topic shares its version.
Payload models are added with the increment that first needs them (:data:`PAYLOAD_MODELS`).
"""

from __future__ import annotations

from contracts import (
    catalog,
    contacts,
    forecast,
    lists,
    operations,
    rf,
    schedule,
    status,
    tasks,
    topics,
)
from contracts.clock import ClockSet
from contracts.payload import Payload

# 2.1 Planning and reference data
CONTACT_SCHEDULE_UPDATE = "mission-planning.contact-schedule.update.v1"
ACTIVITY_ADD = "mission-planning.activity.add.v1"
ACTIVITY_COMPLETE = "passplan.activity.complete.v1"
ACTIVITY_REMOVE = "passplan-administrator.activity.remove.v1"
DYNAMIC_LIST_UPDATE = "passplan.dynamic-list.update.v1"
PROCEDURE_UPDATE = "passplan.procedure.update.v1"
PROCEDURE_RETIRE = "passplan.procedure.retire.v1"
TEMPLATE_UPDATE = "passplan.template.update.v1"
TEMPLATE_RETIRE = "passplan.template.retire.v1"
SPACECRAFT_STATE_REPORT = "command-control.spacecraft-state.report.v1"
SIGNAL_ACQUIRE = "ground.signal.acquire.v1"
SIGNAL_LOSE = "ground.signal.lose.v1"
CLOCK_SET = "sim-clock.clock.set.v1"
# 2.2 Task commands and status
TASK_EXECUTE = "passplan.task.execute.v1"
TASK_CANCEL = "passplan.task.cancel.v1"
TASK_BEGIN = "command-control.task.begin.v1"
TASK_ADVANCE = "command-control.task.advance.v1"
TASK_PROMPT_REQUEST = "command-control.task.prompt.v1"
TASK_FINISH = "command-control.task.finish.v1"
# 2.3 Contact execution and task state
CONTACT_REJECT = "passplan.contact.reject.v1"
CONTACT_START = "passplan.contact.start.v1"
CONTACT_STOP = "passplan.contact.stop.v1"
CONTACT_HOLD = "passplan.contact.hold.v1"
CONTACT_RESUME = "passplan.contact.resume.v1"
CONTACT_COMPLETE = "passplan.contact.complete.v1"
TASK_PROMPT = "passplan.task.prompt.v1"
TASK_STALL = "passplan.task.stall.v1"
TASK_RECOVER = "passplan.task.recover.v1"
TASK_COMPLETE = "passplan.task.complete.v1"
APPROVAL_REQUEST = "passplan.approval.request.v1"
# 2.4 Requests, alerts and forecasts
CONTACT_REQUEST = "passplan.contact.request.v1"
ALERT_RAISE = "passplan.alert.raise.v1"
FORECAST_UPDATE = "passplan.forecast.update.v1"
# 2.5 Operator actions
OPERATOR_ACTION_RECORD = "passplan.operator-action.record.v1"
# Emulated RF path, internal to the emulators (design.md §2.2). Ground forwards each payload
# unchanged on its own topic, so each topic keeps one producer.
TELECOMMAND_SEND = "command-control.uplink.send.v1"
TELECOMMAND_FORWARD = "ground.space-uplink.send.v1"
TELEMETRY_SEND = "spacecraft.space-downlink.send.v1"
TELEMETRY_FORWARD = "ground.downlink.send.v1"

EVENT_TOPICS: dict[str, str] = {
    CONTACT_SCHEDULE_UPDATE: topics.CONTACT_SCHEDULE.name,
    ACTIVITY_ADD: topics.MISSION_PLANNING_ACTIVITY.name,
    ACTIVITY_COMPLETE: topics.PASSPLAN_ACTIVITY.name,
    ACTIVITY_REMOVE: topics.ADMINISTRATOR_ACTIVITY.name,
    DYNAMIC_LIST_UPDATE: topics.DYNAMIC_LIST.name,
    PROCEDURE_UPDATE: topics.PROCEDURE.name,
    PROCEDURE_RETIRE: topics.PROCEDURE.name,
    TEMPLATE_UPDATE: topics.TEMPLATE.name,
    TEMPLATE_RETIRE: topics.TEMPLATE.name,
    SPACECRAFT_STATE_REPORT: topics.SPACECRAFT_STATE.name,
    SIGNAL_ACQUIRE: topics.CONTACT_STATUS.name,
    SIGNAL_LOSE: topics.CONTACT_STATUS.name,
    CLOCK_SET: topics.CLOCK.name,
    TASK_EXECUTE: topics.PASSPLAN_TASK.name,
    TASK_CANCEL: topics.PASSPLAN_TASK.name,
    TASK_BEGIN: topics.COMMAND_CONTROL_TASK.name,
    TASK_ADVANCE: topics.COMMAND_CONTROL_TASK.name,
    TASK_PROMPT_REQUEST: topics.COMMAND_CONTROL_TASK.name,
    TASK_FINISH: topics.COMMAND_CONTROL_TASK.name,
    CONTACT_REJECT: topics.PASSPLAN_CONTACT.name,
    CONTACT_START: topics.PASSPLAN_CONTACT.name,
    CONTACT_STOP: topics.PASSPLAN_CONTACT.name,
    CONTACT_HOLD: topics.PASSPLAN_CONTACT.name,
    CONTACT_RESUME: topics.PASSPLAN_CONTACT.name,
    CONTACT_COMPLETE: topics.PASSPLAN_CONTACT.name,
    TASK_PROMPT: topics.PASSPLAN_TASK.name,
    TASK_STALL: topics.PASSPLAN_TASK.name,
    TASK_RECOVER: topics.PASSPLAN_TASK.name,
    TASK_COMPLETE: topics.PASSPLAN_TASK.name,
    APPROVAL_REQUEST: topics.PASSPLAN_CONTACT.name,
    CONTACT_REQUEST: topics.CONTACT_REQUEST.name,
    ALERT_RAISE: topics.ALERT.name,
    FORECAST_UPDATE: topics.FORECAST.name,
    OPERATOR_ACTION_RECORD: topics.OPERATOR_ACTION.name,
    TELECOMMAND_SEND: topics.UPLINK.name,
    TELECOMMAND_FORWARD: topics.SPACE_UPLINK.name,
    TELEMETRY_SEND: topics.SPACE_DOWNLINK.name,
    TELEMETRY_FORWARD: topics.DOWNLINK.name,
}


def topic_for(event_type: str) -> str:
    """The topic an event type is published on. Raises ``KeyError`` for an unknown type."""
    return EVENT_TOPICS[event_type]


PAYLOAD_MODELS: dict[str, type[Payload]] = {
    CONTACT_SCHEDULE_UPDATE: schedule.ContactScheduleUpdate,
    ACTIVITY_ADD: lists.ActivityAdd,
    ACTIVITY_COMPLETE: lists.ActivityComplete,
    ACTIVITY_REMOVE: lists.ActivityRemove,
    DYNAMIC_LIST_UPDATE: lists.DynamicListUpdate,
    PROCEDURE_UPDATE: catalog.ProcedureUpdate,
    PROCEDURE_RETIRE: catalog.ProcedureRetire,
    TEMPLATE_UPDATE: catalog.TemplateUpdate,
    TEMPLATE_RETIRE: catalog.TemplateRetire,
    CLOCK_SET: ClockSet,
    SPACECRAFT_STATE_REPORT: status.SpacecraftStateReport,
    SIGNAL_ACQUIRE: status.ContactSignal,
    SIGNAL_LOSE: status.ContactSignal,
    TASK_EXECUTE: tasks.TaskExecute,
    TASK_CANCEL: tasks.TaskCancel,
    TASK_BEGIN: tasks.TaskBegin,
    TASK_ADVANCE: tasks.TaskAdvance,
    TASK_PROMPT_REQUEST: tasks.TaskPrompt,
    TASK_FINISH: tasks.TaskFinish,
    CONTACT_REJECT: contacts.ContactReject,
    CONTACT_START: contacts.ContactStart,
    CONTACT_STOP: contacts.ContactStop,
    CONTACT_COMPLETE: contacts.ContactComplete,
    TASK_COMPLETE: contacts.TaskComplete,
    TASK_PROMPT: contacts.TaskPromptNotice,
    TASK_STALL: contacts.TaskStall,
    TASK_RECOVER: contacts.TaskRecover,
    ALERT_RAISE: contacts.AlertRaise,
    CONTACT_HOLD: operations.ContactHoldNotice,
    CONTACT_RESUME: operations.ContactResumeNotice,
    APPROVAL_REQUEST: operations.ApprovalRequest,
    CONTACT_REQUEST: operations.ContactRequest,
    OPERATOR_ACTION_RECORD: operations.OperatorActionRecord,
    FORECAST_UPDATE: forecast.ForecastUpdate,
    TELECOMMAND_SEND: rf.Telecommand,
    TELECOMMAND_FORWARD: rf.Telecommand,
    TELEMETRY_SEND: rf.TelemetryFrame,
    TELEMETRY_FORWARD: rf.DownlinkFrame,
}
"""The payload model of each event type that has one so far."""
