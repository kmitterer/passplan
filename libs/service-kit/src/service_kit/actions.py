"""``event.action`` values: ``<item>-<past verb>`` (docs/logging.md §2).

Business and lifecycle events log one of these. Add a value here before using it.
"""

SERVICE_STARTED = "service-started"
SERVICE_STOPPED = "service-stopped"
SHUTDOWN_REQUESTED = "shutdown-requested"
DEPENDENCY_AVAILABLE = "dependency-available"
DEPENDENCY_UNAVAILABLE = "dependency-unavailable"
DEPENDENCY_CONNECTED = "dependency-connected"
CLOCK_SET = "clock-set"
CLOCK_RESTORED = "clock-restored"
CLOCK_RECEIVED = "clock-received"
EVENT_IGNORED = "event-ignored"
REQUEST_HANDLED = "request-handled"
REQUEST_FAILED = "request-failed"
MIGRATIONS_APPLIED = "migrations-applied"
OFFSET_NOT_COMMITTED = "offset-not-committed"
EVENT_DUPLICATE = "event-duplicate"
OUTBOX_PUBLISHED = "outbox-published"
# passplan-administrator: content and catalog (design.md §5.1)
CONTENT_REJECTED = "content-rejected"
PROCEDURE_UPDATED = "procedure-updated"
PROCEDURE_RETIRED = "procedure-retired"
TEMPLATE_UPDATED = "template-updated"
TEMPLATE_RETIRED = "template-retired"
# Dynamic lists (design.md §5.3)
ACTIVITY_ADDED = "activity-added"
ACTIVITY_MOVED = "activity-moved"
ACTIVITY_REMOVED = "activity-removed"
ACTIVITY_COMPLETED = "activity-completed"
# mission-planning (design.md §6.1)
SCENARIO_LOADED = "scenario-loaded"
SCHEDULE_PUBLISHED = "schedule-published"
LOAD_FILE_WRITTEN = "load-file-written"
ACTIVITY_ISSUED = "activity-issued"
ACTIVITY_OUTCOME_RECORDED = "activity-outcome-recorded"
CYCLE_STEP_COMPLETED = "cycle-step-completed"
