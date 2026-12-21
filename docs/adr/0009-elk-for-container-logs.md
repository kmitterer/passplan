# ADR 0009: Container logs go to Elasticsearch through Filebeat

- Status: Accepted for the log format. The stack (Filebeat, Elasticsearch, Kibana) is
  **deferred**: not part of the initial development (BD-93)
- Date: 2026-12-21

## Context

A contact is run by several containers. Finding out why a task failed means following it
through passplan-executive, command-control, ground and spacecraft. We want one place to
search all their logs, and one format fixed before the first application is written.

## Decision

- Applications write **one JSON object per line to stdout**, using Elastic Common Schema
  (ECS) field names. They don't know that Elasticsearch exists.
- **Filebeat** reads the container log files and sends them to **Elasticsearch**; **Kibana**
  is the search UI. All three run in Docker Compose. On Kubernetes, Filebeat would be a
  DaemonSet.
- **No Logstash in v1.** The applications already write the final format, so there is
  nothing to transform. No Kafka buffer either: Filebeat keeps its place in the log files
  and catches up after an outage.
- An index template, a retention policy and a data stream are created by a one-shot
  container before Filebeat starts.
- The format, fields and settings are in [logging.md](../logging.md).

## Alternatives considered

- **With Logstash** (the "L" in ELK): needed only for heavy transformation, and it uses
  several hundred MB of memory.
- **Grafana Loki**: lighter, but it indexes only labels, so searching by field is slower.
- **Sending from the application**: ties an application's health to the logging stack.

## Consequences

- Elasticsearch and Kibana would probably use the largest share of the demo's memory, which
  is why the stack is deferred. It can be hosted elsewhere later. Until then, logs are read
  with `docker compose logs`.
- Logs can be lost, so they are not the record of what happened. That is PostgreSQL and
  the events. Rates and latencies stay in Prometheus metrics.
