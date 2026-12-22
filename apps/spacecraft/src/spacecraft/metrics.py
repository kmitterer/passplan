"""spacecraft metrics (design.md §9), next to the kit's RED and event metrics."""

from __future__ import annotations

from prometheus_client import Counter

COMMANDS = Counter(
    "spacecraft_commands",
    "Telecommands received by the vehicles, by result (accepted, rejected, unknown-scid)",
    ["result"],
)
FRAMES_SENT = Counter("spacecraft_frames_sent", "Telemetry frames sent by the vehicles")
