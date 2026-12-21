"""Prometheus metrics shared by every application (design.md §9).

RED metrics for HTTP by route template, events consumed and published by type, consumer
lag, and dropped log records. They live in the default registry, served at ``/metrics``.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "http_requests",
    "HTTP requests handled, by method, route template and status code",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration, by method, route template and status code",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "HTTP requests being handled")
EVENTS_PUBLISHED = Counter("events_published", "Events published to Kafka, by type", ["type"])
EVENTS_CONSUMED = Counter("events_consumed", "Events consumed from Kafka, by type", ["type"])
CONSUMER_LAG = Gauge(
    "kafka_consumer_lag",
    "Messages not yet consumed, by topic and partition",
    ["topic", "partition"],
)
LOG_RECORDS_DROPPED = Counter(
    "log_records_dropped", "Log records dropped because the log queue was full"
)
DEPENDENCY_UP = Gauge(
    "dependency_up", "1 when a readiness dependency is reachable, else 0", ["dependency"]
)
