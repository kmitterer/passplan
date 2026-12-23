# ADR 0006: passplan-executive stores its state in PostgreSQL and publishes events through an outbox

- Status: Accepted
- Date: 2026-12-13

## Context

passplan-executive must survive restarts without losing passes, activities, approvals,
execution modes or the pause state (REQ-062). Its state changes and the events
announcing them must not diverge (REQ-061). The service process should stay
stateless (twelve-factor), so it can run on Kubernetes.

## Decision

- passplan-executive owns a **PostgreSQL** database, with schema migrations versioned by Alembic.
- State changes and their outgoing events are written in **one transaction**: an
  `outbox` row per event. A relay task publishes the rows to Kafka.
- Consumers de-duplicate with an `inbox` table of handled event IDs.
- passplan-executive runs as a **single active instance** (`replicas: 1`, `Recreate`).

## Alternatives considered

- **SQLite on a volume**: fewer containers, but it ties state to one pod's
  volume and makes the Kubernetes story worse.
- **Event sourcing from Kafka only**: no database, but rebuild logic and
  queries are more complex than a prototype needs.
- **Publish directly to Kafka after commit**: simpler, but a crash between the
  commit and the publish loses events.

## Consequences

- One more container in the demo (PostgreSQL), used only by passplan-executive.
- Events are delivered at least once, so consumers must be idempotent (they key on the CloudEvents `id`).
- Single-instance execution avoids distributed timer coordination. Sharding by SCID can come later if needed.
- `replicas: 1` with `Recreate` does not guarantee *at most* one instance on Kubernetes: a
  pod stuck terminating, or a node cut off from the control plane, can overlap its
  replacement. Two instances would both run timers and send `task.execute` with different
  execution IDs, which command-control's idempotency doesn't catch. Compose (v1) runs one
  container, so v1 is not affected. v2 needs leader election with a fencing epoch (design §8).
