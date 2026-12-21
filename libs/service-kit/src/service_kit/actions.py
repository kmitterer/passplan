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
