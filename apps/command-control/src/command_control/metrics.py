"""command-control metrics (design.md §9), next to the kit's RED and event metrics."""

from __future__ import annotations

from prometheus_client import Counter, Gauge

EXECUTIONS = Counter(
    "command_control_executions",
    "Task executions finished, by result (pass, fail, cancelled)",
    ["result"],
)
EXECUTIONS_RUNNING = Gauge(
    "command_control_executions_running", "Task executions requested or running now"
)
COMMANDS = Counter(
    "command_control_commands",
    "Commands sent by procedures, by result (accepted, rejected, not-verified, ground)",
    ["result"],
)
REPORTS = Counter(
    "command_control_state_reports", "Telemetry frames decoded into spacecraft-state reports"
)
