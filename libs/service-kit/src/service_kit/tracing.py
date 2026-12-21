"""OpenTelemetry tracing with W3C ``traceparent`` propagation (design.md §9).

No exporter runs by default: spans exist so that trace and span IDs reach the logs, the
HTTP headers and the CloudEvents ``traceparent`` extension.
"""

from __future__ import annotations

from collections.abc import Mapping

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

PROPAGATOR = TraceContextTextMapPropagator()
_configured = False


def setup_tracing(service_name: str, service_version: str) -> None:
    """Install the SDK tracer provider once per process."""
    global _configured  # noqa: PLW0603 - one provider per process
    if _configured:
        return
    resource = Resource.create({"service.name": service_name, "service.version": service_version})
    trace.set_tracer_provider(TracerProvider(resource=resource))
    _configured = True


def tracer() -> trace.Tracer:
    """The service-kit tracer."""
    return trace.get_tracer("service_kit")


def extract(carrier: Mapping[str, str]) -> otel_context.Context:
    """Read W3C trace context from headers or a CloudEvent's extension attributes."""
    return PROPAGATOR.extract(carrier=dict(carrier))


def current_traceparent() -> str | None:
    """The ``traceparent`` of the current span, or ``None`` when there is none."""
    carrier: dict[str, str] = {}
    PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")


def current_ids() -> tuple[str, str] | None:
    """``(trace.id, span.id)`` of the current span as hex, or ``None``."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None
    return f"{span_context.trace_id:032x}", f"{span_context.span_id:016x}"
