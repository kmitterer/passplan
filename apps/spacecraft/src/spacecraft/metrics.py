"""spacecraft metrics (design.md §9), next to the kit's RED and event metrics."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

COMMANDS = Counter(
    "spacecraft_commands",
    "Telecommands received by the vehicles, by result (accepted, rejected, unknown-scid)",
    ["result"],
)
FRAMES_SENT = Counter("spacecraft_frames_sent", "Telemetry frames sent by the vehicles")
TICK_SECONDS = Histogram(
    "spacecraft_tick_seconds",
    "Real time a tick takes, by phase (send: frames sent and acknowledged; save: Redis)",
    ["phase"],
    buckets=(0.002, 0.005, 0.01, 0.02, 0.033, 0.05, 0.1, 0.2, 0.5),
)
FRAME_LATENESS = Histogram(
    "spacecraft_frame_lateness_seconds",
    "Real time between a frame's simulated time and the tick that sends it",
    buckets=(0.002, 0.005, 0.01, 0.02, 0.033, 0.05, 0.1, 0.2, 0.5),
)
