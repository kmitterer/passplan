# ADR 0003: Apache Kafka as the event broker

- Status: Accepted
- Date: 2026-12-13

## Context

passplan is a drop-in orchestrator for an event-driven operations system. Every
application exchanges schedules, SPC loads, dynamic lists, procedure-catalog
changes, telemetry and pass status as events. The demo runs on one laptop under
Docker Compose, but the integration pattern should look like a production event
system.

## Decision

Use **Apache Kafka** as the single event broker. Events use a **CloudEvents**
envelope on versioned topics. For the demo, run **one Kafka node in KRaft mode**
(no ZooKeeper).

## Alternatives considered

- **NATS JetStream**: lighter on a laptop and simpler to run, but less common as
  the backbone of production ops event systems.
- **Redpanda**: Kafka-compatible and lighter, but a different product than many
  target environments run. Since it speaks the Kafka API, switching later is cheap.

## Consequences

- Durable, replayable topics, so applications can rebuild state from history.
- Kafka is the heaviest container in the demo; it needs memory limits set in Compose.
- Applications use only the Kafka client API, so a Kafka-compatible broker could replace it.
- Topic names, partitioning (e.g. by spacecraft ID) and schemas are set in the architecture work.
