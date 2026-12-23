"""Every Redis key, and the only place that builds them (docs/redis-keys.md).

Pattern: ``<service>:<entity>:<id>[:<attribute>]``. The service is the application that
owns the key; its Redis user can reach only that prefix. IDs come from events and
requests, so each is checked before use: letters, digits, ``-``, ``_`` and ``.``, at most
64 characters. A new pattern goes in the catalog before it goes here.
"""

from __future__ import annotations

import re
from typing import Final

ID_RE: Final = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CACHE_VERSION: Final = "v1"

PASSPLAN_EXECUTIVE: Final = "passplan-executive"
PASSPLAN_UI: Final = "passplan-ui"
PASSPLAN_ADMINISTRATOR: Final = "passplan-administrator"
SIM_CLOCK: Final = "sim-clock"
MISSION_PLANNING: Final = "mission-planning"
COMMAND_CONTROL: Final = "command-control"
GROUND: Final = "ground"
SPACECRAFT: Final = "spacecraft"
SERVICES: Final = frozenset(
    {
        PASSPLAN_EXECUTIVE,
        PASSPLAN_UI,
        PASSPLAN_ADMINISTRATOR,
        SIM_CLOCK,
        MISSION_PLANNING,
        COMMAND_CONTROL,
        GROUND,
        SPACECRAFT,
    }
)


class InvalidKeyPartError(ValueError):
    """An ID or service name that may not be part of a key."""


def check_id(value: str) -> str:
    """Return ``value`` if it is a valid ID; raise :class:`InvalidKeyPartError` otherwise."""
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise InvalidKeyPartError("invalid ID for a Redis key")
    return value


def _key(service: str, *parts: str) -> str:
    if service not in SERVICES:
        raise InvalidKeyPartError("unknown service")
    return ":".join((service, *parts))


def offset(service: str, topic: str, partition: int) -> str:
    """``{service}:offset:{topic}:{partition}``: the last event applied from a partition."""
    if isinstance(partition, bool) or not isinstance(partition, int) or partition < 0:
        raise InvalidKeyPartError("invalid partition")
    return _key(service, "offset", check_id(topic), str(partition))


class Executive:
    """passplan-executive: a cache in front of PostgreSQL (redis-keys.md §3)."""

    CONTACTS_ACTIVE: Final = _key(PASSPLAN_EXECUTIVE, "contacts", "active")

    @staticmethod
    def contact(contact_id: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "contact", check_id(contact_id))

    @staticmethod
    def contact_tasks(contact_id: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "contact", check_id(contact_id), "tasks")

    @staticmethod
    def task(task_id: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "task", check_id(task_id))

    @staticmethod
    def spacecraft_dynamic_list(scid: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "spacecraft", check_id(scid), "dynamic-list")

    @staticmethod
    def spacecraft_state(scid: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "spacecraft", check_id(scid), "state")

    @staticmethod
    def forecast_cache(scid: str) -> str:
        return _key(PASSPLAN_EXECUTIVE, "cache", CACHE_VERSION, "forecast", check_id(scid))

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(PASSPLAN_EXECUTIVE, topic, partition)

    @staticmethod
    def contact_lock(contact_id: str) -> str:
        """Reserved (O-3): only needed if contacts run in separate workers."""
        return _key(PASSPLAN_EXECUTIVE, "lock", "contact", check_id(contact_id))


class Ui:
    """passplan-ui: its only store; everything can be rebuilt (redis-keys.md §4)."""

    CONTACTS_ACTIVE: Final = _key(PASSPLAN_UI, "contacts", "active")
    PROMPTS_OPEN: Final = _key(PASSPLAN_UI, "prompts", "open")
    ALERTS_RECENT: Final = _key(PASSPLAN_UI, "alerts", "recent")
    SCIDS: Final = _key(PASSPLAN_UI, "scids")

    @staticmethod
    def contact(contact_id: str) -> str:
        return _key(PASSPLAN_UI, "contact", check_id(contact_id))

    @staticmethod
    def contact_tasks(contact_id: str) -> str:
        return _key(PASSPLAN_UI, "contact", check_id(contact_id), "tasks")

    @staticmethod
    def task(task_id: str) -> str:
        return _key(PASSPLAN_UI, "task", check_id(task_id))

    @staticmethod
    def spacecraft_contacts(scid: str) -> str:
        return _key(PASSPLAN_UI, "spacecraft", check_id(scid), "contacts")

    @staticmethod
    def spacecraft_dynamic_list(scid: str) -> str:
        return _key(PASSPLAN_UI, "spacecraft", check_id(scid), "dynamic-list")

    @staticmethod
    def spacecraft_status(scid: str) -> str:
        return _key(PASSPLAN_UI, "spacecraft", check_id(scid), "status")

    @staticmethod
    def prompt(prompt_id: str) -> str:
        return _key(PASSPLAN_UI, "prompt", check_id(prompt_id))

    @staticmethod
    def forecast_cache(scid: str) -> str:
        return _key(PASSPLAN_UI, "cache", CACHE_VERSION, "forecast", check_id(scid))

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(PASSPLAN_UI, topic, partition)


class CommandControl:
    """command-control (redis-keys.md §6)."""

    EXECUTIONS_ACTIVE: Final = _key(COMMAND_CONTROL, "executions", "active")

    @staticmethod
    def execution(execution_id: str) -> str:
        return _key(COMMAND_CONTROL, "execution", check_id(execution_id))

    @staticmethod
    def spacecraft_state(scid: str) -> str:
        return _key(COMMAND_CONTROL, "spacecraft", check_id(scid), "state")

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(COMMAND_CONTROL, topic, partition)


class MissionPlanning:
    """mission-planning (redis-keys.md §6)."""

    @staticmethod
    def spacecraft_schedule(scid: str) -> str:
        return _key(MISSION_PLANNING, "spacecraft", check_id(scid), "schedule")

    @staticmethod
    def spacecraft_activities(scid: str) -> str:
        return _key(MISSION_PLANNING, "spacecraft", check_id(scid), "activities")

    @staticmethod
    def spacecraft_outcomes(scid: str) -> str:
        return _key(MISSION_PLANNING, "spacecraft", check_id(scid), "outcomes")

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(MISSION_PLANNING, topic, partition)


class Spacecraft:
    """spacecraft (redis-keys.md §6)."""

    @staticmethod
    def vehicle(scid: str) -> str:
        return _key(SPACECRAFT, "vehicle", check_id(scid))

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(SPACECRAFT, topic, partition)


class Ground:
    """ground (redis-keys.md §6)."""

    SCHEDULES: Final = _key(GROUND, "schedules")
    CONTACTS_ACQUIRED: Final = _key(GROUND, "contacts", "acquired")

    @staticmethod
    def contact(contact_id: str) -> str:
        return _key(GROUND, "contact", check_id(contact_id))

    @staticmethod
    def offset(topic: str, partition: int) -> str:
        return offset(GROUND, topic, partition)


class SimClock:
    """sim-clock (redis-keys.md §6)."""

    CLOCK_ANCHOR: Final = _key(SIM_CLOCK, "clock", "anchor")
    FAULTS_POSTED: Final = _key(SIM_CLOCK, "faults", "posted")
    """Set: indices of the scenario runner's entries that were posted (design.md §6.8)."""
    FAULTS_POSTED_AT: Final = _key(SIM_CLOCK, "faults", "posted-at")
    """Hash: entry index -> when it was posted (simulated)."""
    FAULTS_REJECTED: Final = _key(SIM_CLOCK, "faults", "rejected")
    """Set: indices of entries the target refused with a 4xx (not retried)."""
    FAULTS_ADDED: Final = _key(SIM_CLOCK, "faults", "added")
    """List: entries added with ``POST /v1/scenario/faults`` (JSON), in order."""
