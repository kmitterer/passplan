# ADR 0008: Redis holds the state an application reads back after a restart

- Status: Accepted
- Date: 2026-12-21

## Context

Several applications build their working state from Kafka events. After a restart they
would have to read those events again. That is slow, and most topics keep events for only
12 hours, so it isn't always possible. passplan-executive already keeps its state in
PostgreSQL (ADR 0006), but passplan-ui and the emulators have no store of their own.

## Decision

- Run one **Redis** instance. It keeps its data on disk (append-only file, flushed every
  second), so it also survives its own restart.
- **PostgreSQL stays the source of truth** for anything that must not be lost: contact
  executions, tasks, approvals, modes, holds and dynamic lists. For passplan-executive,
  Redis is only a cache in front of it. No start, cancel or grading decision reads Redis.
- **Applications without a database** (passplan-ui and the emulators) keep their working
  state in Redis.
- **State and position are saved together.** An application that builds state in Redis from
  a topic writes the new state and that partition's offset in one `MULTI`/`EXEC`. After a
  restart it loads the state and continues from the next offset, so it neither repeats nor
  misses an event.
- passplan-executive continues from its committed Kafka position. Its `inbox` table drops
  the few events that arrive twice (ADR 0006). Its outbox relay refreshes the Redis copies
  in commit order, after the PostgreSQL commit.
- **If Redis is empty,** an application rebuilds from the source named in the "If lost"
  column of the key catalog.
- **One application owns each key.** Its Redis user can reach only its own prefix. Redis is
  never a way to share data between applications.
- Key names, types and expiry are in [redis-keys.md](../redis-keys.md).

## Alternatives considered

- **Replay Kafka on every restart**: nothing to add, but slow, and limited by retention.
- **A PostgreSQL database for every application**: durable, but more schemas and
  migrations than the UI and the emulators need.
- **Redis as passplan-executive's main store**: fast, but losing the last second of
  writes could lose an operator's hold or a task result.

## Consequences

- One more container, and a second copy of some state. The copy can be briefly behind
  PostgreSQL, so it is used only for views.
- Redis measures expiry in real time, while passplan runs on simulated time. Anything kept
  for a simulated period is deleted by its owner, not by a TTL.
- The single instance is enough for the demo. redis-keys.md says what a cluster would need.
