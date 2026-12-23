"""Kafka topics: the single source of truth (event-catalog.md §3, design.md §2.2).

``kafka-init`` creates exactly these topics. Its input file,
``deploy/compose/kafka/topics.txt``, is generated from this module
(``python -m contracts.topics``) and a unit test fails if the two differ.
Applications never create topics.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

PARTITIONS = 3
"""Every topic has three partitions in the demo, enough to show keyed ordering."""

HOUR_MS = 3_600_000
RETENTION_12H_MS = 12 * HOUR_MS
RETENTION_7D_MS = 7 * 24 * HOUR_MS


@dataclass(frozen=True, slots=True)
class TopicSpec:
    """One topic: its producer role, key and retention."""

    name: str
    producer: str
    key: str
    compacted: bool = False
    retention_ms: int = RETENTION_12H_MS
    partitions: int = PARTITIONS

    def configs(self) -> dict[str, str]:
        """Topic-level configuration for ``kafka-topics --config``."""
        if self.compacted:
            return {"cleanup.policy": "compact"}
        return {"cleanup.policy": "delete", "retention.ms": str(self.retention_ms)}


SCID = "SCID"

# Planning and reference data
CONTACT_SCHEDULE = TopicSpec("mission-planning.contact-schedule.v1", "mission-planning", SCID, True)
MISSION_PLANNING_ACTIVITY = TopicSpec(
    "mission-planning.activity.v1", "mission-planning", SCID, retention_ms=RETENTION_7D_MS
)
PASSPLAN_ACTIVITY = TopicSpec(
    "passplan.activity.v1", "passplan", SCID, retention_ms=RETENTION_7D_MS
)
# activity.remove has its own topic, so every topic has one producer (BD-103)
ADMINISTRATOR_ACTIVITY = TopicSpec(
    "passplan-administrator.activity.v1",
    "passplan-administrator",
    SCID,
    retention_ms=RETENTION_7D_MS,
)
DYNAMIC_LIST = TopicSpec("passplan.dynamic-list.v1", "passplan", SCID, True)
PROCEDURE = TopicSpec("passplan.procedure.v1", "passplan", "procedure ID", True)
TEMPLATE = TopicSpec("passplan.template.v1", "passplan", "contact type", True)
SPACECRAFT_STATE = TopicSpec("command-control.spacecraft-state.v1", "command-control", SCID, True)
CONTACT_STATUS = TopicSpec("ground.contact-status.v1", "ground", SCID)
CLOCK = TopicSpec("sim-clock.clock.v1", "sim-clock", "clock", True)
# Tasks, contacts, requests, alerts, forecasts, operator actions
PASSPLAN_TASK = TopicSpec("passplan.task.v1", "passplan", SCID)
COMMAND_CONTROL_TASK = TopicSpec("command-control.task.v1", "command-control", SCID)
PASSPLAN_CONTACT = TopicSpec("passplan.contact.v1", "passplan", SCID)
CONTACT_REQUEST = TopicSpec("passplan.contact-request.v1", "passplan", SCID)
OPERATOR_ACTION = TopicSpec("passplan.operator-action.v1", "passplan", SCID)
ALERT = TopicSpec("passplan.alert.v1", "passplan", SCID)
FORECAST = TopicSpec("passplan.forecast.v1", "passplan", SCID, True)
# Emulated RF path, internal to the emulators (design.md §2.2)
UPLINK = TopicSpec("command-control.uplink.v1", "command-control", SCID)
SPACE_UPLINK = TopicSpec("ground.space-uplink.v1", "ground", SCID)
SPACE_DOWNLINK = TopicSpec("spacecraft.space-downlink.v1", "spacecraft", SCID)
DOWNLINK = TopicSpec("ground.downlink.v1", "ground", SCID)

TOPICS: tuple[TopicSpec, ...] = (
    CONTACT_SCHEDULE,
    MISSION_PLANNING_ACTIVITY,
    PASSPLAN_ACTIVITY,
    ADMINISTRATOR_ACTIVITY,
    DYNAMIC_LIST,
    PROCEDURE,
    TEMPLATE,
    SPACECRAFT_STATE,
    CONTACT_STATUS,
    CLOCK,
    PASSPLAN_TASK,
    COMMAND_CONTROL_TASK,
    PASSPLAN_CONTACT,
    CONTACT_REQUEST,
    OPERATOR_ACTION,
    ALERT,
    FORECAST,
    UPLINK,
    SPACE_UPLINK,
    SPACE_DOWNLINK,
    DOWNLINK,
)

TOPICS_BY_NAME: dict[str, TopicSpec] = {topic.name: topic for topic in TOPICS}


def render_topics_file(topics: tuple[TopicSpec, ...] = TOPICS) -> str:
    """The kafka-init input: ``<name> <partitions> <key=value,...>`` per line."""
    lines = [
        "# Generated from libs/contracts/src/contracts/topics.py. Do not edit.",
        "# Regenerate: uv run python -m contracts.topics > deploy/compose/kafka/topics.txt",
        "# <topic> <partitions> <config,...>",
    ]
    for topic in topics:
        configs = ",".join(f"{key}={value}" for key, value in sorted(topic.configs().items()))
        lines.append(f"{topic.name} {topic.partitions} {configs}")
    return "\n".join(lines) + "\n"


def main() -> None:
    """Print the kafka-init topics file."""
    sys.stdout.buffer.write(render_topics_file().encode("utf-8"))  # LF on every OS


if __name__ == "__main__":
    main()
