# ADR 0002: Python and FastAPI for every application

- Status: Accepted
- Date: 2026-12-13

## Context

The demo has several containerized applications: passplan-executive, passplan-ui,
passplan-administrator and the mission-planning, command-control, spacecraft,
ground and sim-clock emulators. Operations procedures are already Python
scripts, and orbit propagation (SGP4) has a mature Python library. This is a
quick prototype, so speed of development matters more than raw performance.

## Decision

Write every application in **Python** with **FastAPI** for HTTP APIs.

## Alternatives considered

- **Go**: smaller images and faster startup, but the procedures and SGP4 would
  still be Python, so the project would need two languages.
- **Mixed per app**: each app could use its best-fit language, but that is more
  tooling and more context-switching for a prototype.

## Consequences

- One toolchain, one set of conventions and shared libraries (e.g. event schemas) across all apps.
- Async FastAPI suits the I/O-bound work (Kafka, HTTP calls, timers).
- Python images are larger and slower to start than Go, which is acceptable for a laptop demo.
- The specific tooling (package manager, linter, Kafka client, UI approach) is chosen in the architecture work.
