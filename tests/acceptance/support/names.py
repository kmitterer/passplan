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
ACTIVITY_TOPIC = "passplan.activity.v1"
ACTIVITY_REMOVE = "passplan.activity.remove.v1"
ACTIVITY_COMPLETE = "passplan.activity.complete.v1"

# Mission Planning (design.md §6.1), keyed by SCID.
MP_ACTIVITY_TOPIC = "mission-planning.activity.v1"
MP_ACTIVITY_ADD = "mission-planning.activity.add.v1"
SCHEDULE_TOPIC = "mission-planning.contact-schedule.v1"
SCHEDULE_UPDATE = "mission-planning.contact-schedule.update.v1"

# passplan-executive, used only by the tests expected to fail until increments 4 and 6.
TASK_TOPIC = "passplan.task.v1"
TASK_EXECUTE = "passplan.task.execute.v1"
FORECAST_TOPIC = "passplan.forecast.v1"
FORECAST_UPDATE = "passplan.forecast.update.v1"
