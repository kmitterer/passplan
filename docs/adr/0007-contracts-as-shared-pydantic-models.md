# ADR 0007: Event and API contracts as Pydantic models in a shared package

- Status: Accepted
- Date: 2026-12-13

## Context

All applications are Python (ADR 0002) and live in one workspace (ADR 0004).
passplan must be a drop-in for other systems, so its contracts must also be
readable without Python.

## Decision

- Define every event payload, the CloudEvents envelope and topic names as
  **Pydantic v2 models in `libs/contracts`**. These models are the source of truth.
- Generate **JSON Schema** for each event, plus an **AsyncAPI 3.0** document
  describing topics, into `api/`. A CI check fails if the generated files are stale.
- HTTP contracts are each FastAPI app's OpenAPI document, exported to `api/` the same way.
- Contracts are versioned: additive changes only within `v1`; breaking changes need a new type/topic version.

## Alternatives considered

- **Schema-first** (hand-written AsyncAPI/JSON Schema, generated models):
  language-neutral from the start, but slower to iterate for a Python-only
  prototype.
- **Avro/Protobuf with a schema registry**: strong typing on the wire, but adds
  a registry container and tooling the demo doesn't need.

## Consequences

- One definition, used for validation by every producer and consumer.
- Non-Python integrators use the generated JSON Schema and AsyncAPI files.
- Contract tests validate sample events against the generated schemas.
