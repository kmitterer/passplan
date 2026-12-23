"""Topic and event names (event-catalog.md §2, §3; design.md §5.2, §6.1)."""

from __future__ import annotations

# Sources (CloudEvents `source`, design.md §2.1: the application name).
ADMINISTRATOR = "passplan-administrator"
EXECUTIVE = "passplan-executive"
MISSION_PLANNING = "mission-planning"

# Catalog (design.md §5.2), keyed by procedure ID / contact type.
PROCEDURE_TOPIC = "passplan.procedure.v1"
PROCEDURE_UPDATE = "passplan.procedure.update.v1"
PROCEDURE_RETIRE = "passplan.procedure.retire.v1"
TEMPLATE_TOPIC = "passplan.template.v1"
TEMPLATE_UPDATE = "passplan.template.update.v1"
TEMPLATE_RETIRE = "passplan.template.retire.v1"

# Dynamic lists (design.md §5.2, §5.3), keyed by SCID.
DYNAMIC_LIST_TOPIC = "passplan.dynamic-list.v1"
DYNAMIC_LIST_UPDATE = "passplan.dynamic-list.update.v1"
ACTIVITY_TOPIC = "passplan.activity.v1"  # passplan-executive's `activity.complete` only
ACTIVITY_COMPLETE = "passplan.activity.complete.v1"
# One producer per topic (BD-103, event-catalog.md §2.1): an operator's removal has its own.
ADMIN_ACTIVITY_TOPIC = "passplan-administrator.activity.v1"
ACTIVITY_REMOVE = "passplan-administrator.activity.remove.v1"

# Mission Planning (design.md §6.1), keyed by SCID.
MP_ACTIVITY_TOPIC = "mission-planning.activity.v1"
MP_ACTIVITY_ADD = "mission-planning.activity.add.v1"
SCHEDULE_TOPIC = "mission-planning.contact-schedule.v1"
SCHEDULE_UPDATE = "mission-planning.contact-schedule.update.v1"

# passplan-executive (event-catalog.md §2.2 to §2.4), keyed by SCID.
TASK_TOPIC = "passplan.task.v1"
TASK_EXECUTE = "passplan.task.execute.v1"
TASK_COMPLETE = "passplan.task.complete.v1"
CONTACT_TOPIC = "passplan.contact.v1"
CONTACT_REJECT = "passplan.contact.reject.v1"
CONTACT_START = "passplan.contact.start.v1"
CONTACT_STOP = "passplan.contact.stop.v1"
CONTACT_COMPLETE = "passplan.contact.complete.v1"
ALERT_TOPIC = "passplan.alert.v1"
ALERT_RAISE = "passplan.alert.raise.v1"
FORECAST_TOPIC = "passplan.forecast.v1"
FORECAST_UPDATE = "passplan.forecast.update.v1"
# Increment 5 (design.md §4.8): prompts and the watchdog, on passplan.task.v1.
TASK_PROMPT_NOTICE = "passplan.task.prompt.v1"
TASK_STALL = "passplan.task.stall.v1"
TASK_RECOVER = "passplan.task.recover.v1"
CONTACT_REQUEST_TOPIC = "passplan.contact-request.v1"
OPERATOR_ACTION_TOPIC = "passplan.operator-action.v1"
STALL_CAUSES = {"begin", "advance", "finish"}  # BD-89
# Increment 6 (event-catalog.md §2.3 to §2.5).
CONTACT_HOLD = "passplan.contact.hold.v1"
CONTACT_RESUME = "passplan.contact.resume.v1"
APPROVAL_REQUEST = "passplan.approval.request.v1"  # on passplan.contact.v1
CONTACT_REQUEST = "passplan.contact.request.v1"  # on passplan.contact-request.v1
OPERATOR_ACTION_RECORD = "passplan.operator-action.record.v1"  # E-16

# Task events (design.md §6.3, event-catalog.md §2.2), keyed by SCID. The command-control
# tests publish passplan-executive's requests themselves (support/cc.py).
TASK_CANCEL = "passplan.task.cancel.v1"
COMMAND_CONTROL = "command-control"
CC_TASK_TOPIC = "command-control.task.v1"
TASK_BEGIN = "command-control.task.begin.v1"
TASK_ADVANCE = "command-control.task.advance.v1"
TASK_PROMPT = "command-control.task.prompt.v1"
TASK_FINISH = "command-control.task.finish.v1"
CC_TASK_TYPES = (TASK_BEGIN, TASK_ADVANCE, TASK_PROMPT, TASK_FINISH)

# Telemetry (design.md §6.3, event-catalog.md §2.1), keyed by SCID.
STATE_TOPIC = "command-control.spacecraft-state.v1"
STATE_REPORT = "command-control.spacecraft-state.report.v1"

# ground's signals (design.md §6.5, event-catalog.md §2.1), keyed by SCID.
GROUND = "ground"
SPACECRAFT = "spacecraft"
CONTACT_STATUS_TOPIC = "ground.contact-status.v1"
SIGNAL_ACQUIRE = "ground.signal.acquire.v1"
SIGNAL_LOSE = "ground.signal.lose.v1"

# The emulated RF path (design.md §2.2, §6.3 to §6.5), keyed by SCID. Its event types are not
# named in the spec, so the tests never check them.
UPLINK_TOPIC = "command-control.uplink.v1"
SPACE_UPLINK_TOPIC = "ground.space-uplink.v1"
SPACE_DOWNLINK_TOPIC = "spacecraft.space-downlink.v1"
DOWNLINK_TOPIC = "ground.downlink.v1"
# design.md §6.6: one event type per RF topic.
UPLINK_SEND = "command-control.uplink.send.v1"
SPACE_UPLINK_SEND = "ground.space-uplink.send.v1"
SPACE_DOWNLINK_SEND = "spacecraft.space-downlink.send.v1"
DOWNLINK_SEND = "ground.downlink.send.v1"
