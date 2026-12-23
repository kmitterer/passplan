"""passplan-administrator metrics (design.md §9), next to the kit's RED and event metrics."""

from __future__ import annotations

from prometheus_client import Counter

LIST_EDITS = Counter(
    "dynamic_list_edits",
    "Changes to dynamic lists, by kind (add, move, remove, complete) and who made them",
    ["kind", "source"],
)
CATALOG_CHANGES = Counter(
    "catalog_changes",
    "Procedures and templates published, by kind and change (update, retire)",
    ["kind", "change"],
)
CONTENT_REJECTED = Counter(
    "content_rejected",
    "Content items rejected as invalid, by kind; counted once per content",
    ["kind"],
)
