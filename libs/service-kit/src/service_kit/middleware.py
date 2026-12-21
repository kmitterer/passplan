"""One ASGI middleware for every HTTP request: trace, RED metrics, access log, shutdown.

- Extracts W3C ``traceparent`` from the headers and runs the request in a server span.
- Counts ``http_requests_total`` and observes ``http_request_duration_seconds`` by route
  template (``/v1/contacts/{contact_id}``), so the label set stays small (REQ-904).
- Logs one line per request, except successful ``/healthz``, ``/readyz`` and ``/metrics``.
- After SIGTERM, refuses new requests with 503 (probes and metrics still answer) and counts
  the requests in flight so that shutdown can wait for them (REQ-903).
- Logs an unhandled exception once, as an error, and answers 500 problem+json.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from opentelemetry import trace
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from service_kit import actions, tracing
from service_kit.metrics import HTTP_DURATION, HTTP_REQUESTS
from service_kit.problem import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE_PREFIX
from service_kit.runtime import ServiceRuntime

log = logging.getLogger("service_kit.http")

QUIET_PATHS = frozenset({"/healthz", "/readyz", "/metrics"})
UNMATCHED_ROUTE = "<unmatched>"


class ObservabilityMiddleware:
    def __init__(self, app: ASGIApp, runtime: ServiceRuntime) -> None:
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET")
        if self.runtime.shutting_down and path not in QUIET_PATHS:
            await _send_problem(send, 503, "shutting-down", "The service is shutting down")
            _observe(method, UNMATCHED_ROUTE, 503, 0.0)
            return

        headers = {
            key.decode("latin-1"): value.decode("latin-1")
            for key, value in scope.get("headers", [])
            if key in (b"traceparent", b"tracestate")
        }
        status = {"code": 500, "started": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                status["started"] = True
            await send(message)

        started = time.perf_counter()
        self.runtime.request_started()
        span_name = f"{method} {path}"
        with tracing.tracer().start_as_current_span(
            span_name, context=tracing.extract(headers), kind=trace.SpanKind.SERVER
        ) as span:
            failed = False
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception:
                failed = True
                log.exception(
                    "Request failed",
                    extra=_http_fields(method, path, 500, started)
                    | {"event.action": actions.REQUEST_FAILED, "event.outcome": "failure"},
                )
                if not status["started"]:
                    await _send_problem(send, 500, "internal-error", "Internal Server Error")
                status["code"] = 500
            finally:
                self.runtime.request_finished()
            code = int(status["code"])
            route = _route_template(scope)
            span.update_name(f"{method} {route}")
            span.set_attribute("http.request.method", method)
            span.set_attribute("http.route", route)
            span.set_attribute("http.response.status_code", code)
            duration = time.perf_counter() - started
            _observe(method, route, code, duration)
            if failed or (path in QUIET_PATHS and code < 400):
                return
            log.log(
                logging.WARNING if code >= 500 else logging.INFO,
                "Request handled",
                extra=_http_fields(method, path, code, started)
                | {
                    "event.action": actions.REQUEST_HANDLED,
                    "event.outcome": "failure" if code >= 400 else "success",
                },
            )


def _route_template(scope: Scope) -> str:
    route: Any = scope.get("route")
    template = getattr(route, "path", None)
    return template if isinstance(template, str) else UNMATCHED_ROUTE


def _observe(method: str, route: str, status: int, duration: float) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_DURATION.labels(method, route, str(status)).observe(duration)


def _http_fields(method: str, path: str, status: int, started: float) -> dict[str, Any]:
    return {
        "http.request.method": method,
        "http.response.status_code": status,
        "url.path": path,
        "event.duration": int((time.perf_counter() - started) * 1e9),
    }


async def _send_problem(send: Send, status: int, code: str, title: str) -> None:
    body = json.dumps(
        {"type": f"{PROBLEM_TYPE_PREFIX}{code}", "title": title, "status": status}
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", PROBLEM_MEDIA_TYPE.encode()),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
