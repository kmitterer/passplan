"""ground metrics (design.md §9), next to the kit's RED and event metrics."""

from __future__ import annotations

from prometheus_client import Counter

RF = Counter(
    "ground_rf_events",
    "Telecommands (uplink) and frames (downlink), by direction and outcome "
    "(forwarded, dropped outside a contact)",
    ["direction", "outcome"],
)
SIGNALS = Counter("ground_signals", "Signals published, by kind (acquire, lose)", ["kind"])
