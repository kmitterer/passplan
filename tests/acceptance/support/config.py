"""Where the stack is. Every value comes from docs/design.md and can be overridden by an
environment variable, so the tests can run against another copy of the stack."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# design.md §10.1: the compose file and the host ports (127.0.0.1 only).
COMPOSE_FILE = Path(
    os.environ.get("PASSPLAN_COMPOSE_FILE", REPO_ROOT / "deploy" / "compose" / "docker-compose.yml")
)
COMPOSE_ENV_FILE = os.environ.get("PASSPLAN_COMPOSE_ENV_FILE")  # optional --env-file
COMPOSE_PROJECT = os.environ.get("PASSPLAN_COMPOSE_PROJECT")  # optional -p

HOST = os.environ.get("PASSPLAN_HOST", "127.0.0.1")

# The eight applications: compose service name -> host port (design.md §10.1).
APP_PORTS: dict[str, int] = {
    "passplan-ui": 8100,
    "passplan-executive": 8101,
    "passplan-administrator": 8102,
    "sim-clock": 8103,
    "mission-planning": 8104,
    "command-control": 8105,
    "ground": 8106,
    "spacecraft": 8107,
}
APPS: list[str] = list(APP_PORTS)

# Emulators, for the 128 MB memory target of design.md §10.1. sim-clock is counted as one
# because design.md §6 ("Emulators") lists it; §1 does not label it (see the TC-49 test).
EMULATORS: list[str] = ["mission-planning", "command-control", "ground", "spacecraft", "sim-clock"]

# Infrastructure services (design.md §10.1).
KAFKA_SERVICE = "kafka"
KAFKA_INIT_SERVICE = "kafka-init"
POSTGRES_SERVICE = "postgres"
REDIS_SERVICE = "redis"
ONE_SHOT_SERVICES = {KAFKA_INIT_SERVICE}

KAFKA_BOOTSTRAP = os.environ.get("PASSPLAN_KAFKA_BOOTSTRAP", f"{HOST}:19092")
CLOCK_TOPIC = "sim-clock.clock.v1"  # event-catalog.md §3
CLOCK_KEY = b"clock"  # event-catalog.md §3: key `clock`
CLOCK_EVENT_TYPE = "sim-clock.clock.set.v1"  # event-catalog.md §2.1

# Which applications need which dependency to be ready (design.md §8: "Kafka, PostgreSQL or
# Redis down -> /readyz 503"). Every application reads the clock anchor from Kafka
# (event catalog: `sim-clock.clock.set.v1` consumers "all"; design.md §3: "until an
# application has an anchor it isn't ready"). Only passplan-executive and
# passplan-administrator have a PostgreSQL database (design.md §10.1).
KAFKA_DEPENDENTS: list[str] = APPS
POSTGRES_DEPENDENTS: list[str] = ["passplan-executive", "passplan-administrator"]

# design.md §3 / §2.3 / BD-99: PUT /v1/clock accepts 0 < speed <= 30, the most tests use.
MAX_SPEED = 30

# Bounds on real-time waits, so that a failure is a failure and not a hang.
HTTP_TIMEOUT_S = 2.0
READY_WAIT_S = 120.0
OUTAGE_DETECT_S = 60.0
RECOVERY_S = 90.0


def base_url(app: str) -> str:
    return f"http://{HOST}:{APP_PORTS[app]}"
