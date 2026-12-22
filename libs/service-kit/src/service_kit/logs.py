"""ECS JSON logs on stdout (docs/logging.md, ADR 0009).

- One JSON object per line, with only the fields of logging.md §2; anything else is dropped.
- ``sim.time`` once the clock is known; ``trace.id`` and ``span.id`` whenever there is a span.
- Logging never blocks: lines go through a queue of 10,000; when it is full, new lines are
  dropped and counted in ``log_records_dropped_total``.
- Web server logs (uvicorn) go through the same logger.

Pass fields with ``extra``, for example::

    log.info("Clock set", extra={"event.action": "clock-set", "labels": {"scid": "101"}})
"""

from __future__ import annotations

import logging
import logging.handlers
import queue
import re
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, ClassVar

import ecs_logging
from contracts.fields import format_time

from service_kit import tracing
from service_kit.metrics import LOG_RECORDS_DROPPED

ECS_VERSION = "8.11.0"
QUEUE_SIZE = 10_000

LEVELS: Mapping[int, str] = {
    logging.DEBUG: "debug",
    logging.INFO: "info",
    logging.WARNING: "warn",
    logging.ERROR: "error",
    logging.CRITICAL: "error",
}

EXTRA_FIELDS = frozenset(
    {
        "event.action",
        "event.outcome",
        "event.reason",
        "event.duration",
        "http.request.method",
        "http.response.status_code",
        "url.path",
        "user.name",
        "user.roles",
    }
)
"""Fields an application may pass with ``extra``. The others are set by the logger."""

LABEL_KEYS = frozenset(
    {
        "scid",
        "contact_id",
        "contact_execution_id",
        "activity_id",
        "task_id",
        "execution_id",
        "procedure_id",
        "prompt_id",
        "approval_id",
        "cloudevent_id",
        "cloudevent_type",
        "topic",
    }
)
"""``labels.*``: IDs only."""

OUTCOMES = frozenset({"success", "failure", "unknown"})


def failure_fields(exc: BaseException, **details: Any) -> dict[str, Any]:
    """``event.reason`` as a short code made from the exception's class (``ExecutiveError``
    gives ``executive-error``) and its text in ``details.error`` (logging.md §2: a reason is
    a code, never free text)."""
    name = type(exc).__name__
    code = re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()
    return {"event.reason": code, "details": {**details, "error": str(exc)[:500]}}


_INT_FIELDS = frozenset({"event.duration", "http.response.status_code"})


class EcsFormatter(ecs_logging.StdlibFormatter):
    """Builds the logging.md record from a ``LogRecord`` and drops every other field."""

    _SERVICE_FIELDS: ClassVar[tuple[str, ...]] = (
        "service.name",
        "service.version",
        "service.environment",
    )

    def __init__(
        self,
        *,
        service_name: str,
        service_version: str,
        environment: str,
        sim_time: Callable[[], datetime | None] | None = None,
    ) -> None:
        super().__init__()
        self._service = dict(
            zip(self._SERVICE_FIELDS, (service_name, service_version, environment), strict=True)
        )
        self._sim_time = sim_time

    def format_to_ecs(self, record: logging.LogRecord) -> dict[str, Any]:
        result: dict[str, Any] = {
            "@timestamp": self._record_timestamp(record),
            "ecs.version": ECS_VERSION,
            "log.level": LEVELS.get(record.levelno, "info"),
            "log.logger": record.name,
            "message": _safe_message(record),
            **self._service,
        }
        constant = _constant_message(record)
        if constant is not None:
            result["message"], fixed_details = constant
            if fixed_details:
                result["details"] = fixed_details
        sim_now = self._safe_sim_time()
        if sim_now is not None:
            result["sim.time"] = format_time(sim_now)
        ids = getattr(record, "trace_ids", None)
        if isinstance(ids, tuple) and len(ids) == 2:
            result["trace.id"], result["span.id"] = ids
        for field in EXTRA_FIELDS:
            value = _field_value(field, getattr(record, field, None))
            if value is not None:
                result[field] = value
        labels = getattr(record, "labels", None)
        if isinstance(labels, Mapping):
            kept = {k: str(v) for k, v in labels.items() if k in LABEL_KEYS and v is not None}
            if kept:
                result["labels"] = kept
        details = getattr(record, "details", None)
        if isinstance(details, Mapping) and details:
            result["details"] = result.get("details", {}) | {
                str(k): _plain(v) for k, v in details.items()
            }
        if record.exc_info and record.exc_info[0] is not None:
            result["error.type"] = record.exc_info[0].__name__
            result["error.message"] = str(record.exc_info[1])
            result["error.stack_trace"] = self.formatException(record.exc_info)
        elif record.exc_text:
            result["error.stack_trace"] = record.exc_text
        return result

    def _safe_sim_time(self) -> datetime | None:
        if self._sim_time is None:
            return None
        try:
            return self._sim_time()
        except Exception:
            return None


# Libraries format variables into their messages; logging.md §2 wants constant text. Records
# from loggers that aren't ours get a constant message: known templates map to fixed
# messages with their variables in ``details``; for other templates the placeholders are
# removed and the formatted text goes to ``details.text``. Messages formatted before they
# were logged (no arguments) are cut at a known constant prefix. Our own loggers already log
# constant text (issue #7).
OWN_PACKAGES = frozenset(
    {
        "service_kit",
        "contracts",
        "simclock",
        "passplan_executive",
        "passplan_administrator",
        "passplan_ui",
        "sim_clock",
        "mission_planning",
        "command_control",
        "ground",
        "spacecraft",
    }
)
"""Top-level packages whose loggers write constant messages themselves."""

_KNOWN_TEMPLATES: dict[str, tuple[str, tuple[str | None, ...]]] = {
    # uvicorn
    "Started server process [%d]": ("Server process started", (None,)),
    "Finished server process [%d]": ("Server process finished", (None,)),
    "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)": (
        "Server listening",
        ("scheme", "host", "port"),
    ),
    "Uvicorn running on %s://[%s]:%d (Press CTRL+C to quit)": (
        "Server listening",
        ("scheme", "host", "port"),
    ),
    "Lame duck for %d seconds": ("Draining before shutdown", ("drain_s",)),
    "Cancel %s running task(s), timeout graceful shutdown exceeded": (
        "Cancelling running tasks: graceful shutdown timed out",
        ("tasks",),
    ),
    "Error loading ASGI app factory: %s": ("Error loading ASGI app factory", ("error",)),
    # alembic (alembic/runtime/migration.py)
    "Context impl %s.": ("Migration context ready", ("impl",)),
    "Will assume %s DDL.": ("Migration DDL mode chosen", ("ddl",)),
    "Running %s": ("Migration step running", ("step",)),
}
_KNOWN_PREFIXES: tuple[tuple[str, str], ...] = (
    # uvicorn/config.py logs these already formatted: "Error loading ASGI app. %s" % exc
    ("Error loading ASGI app.", "Error loading ASGI app"),
    ("Error loading custom loop setup function.", "Error loading custom loop setup function"),
)
_PLACEHOLDER = re.compile(r"\s*\[?%[-#0 +]*\d*(?:\.\d+)?[sdrifxa]\]?")


def _is_own(logger_name: str) -> bool:
    return logger_name.split(".", 1)[0] in OWN_PACKAGES


def _constant_message(record: logging.LogRecord) -> tuple[str, dict[str, Any]] | None:
    """For a library's record: a constant message and its details; None to keep it."""
    if _is_own(record.name):
        return None
    if not isinstance(record.msg, str):
        # e.g. logger.error(exc): the text is all variable.
        return "Library error" if record.levelno >= logging.ERROR else "Library message", {
            "text": _safe_message(record)
        }
    template = record.msg
    if record.args:
        known = _KNOWN_TEMPLATES.get(template)
        if known is None:
            return _PLACEHOLDER.sub("", template).strip(), {"text": _safe_message(record)}
        message, names = known
        args = record.args if isinstance(record.args, tuple) else (record.args,)
        details = {
            name: _plain(value)
            for name, value in zip(names, args, strict=False)
            if name is not None
        }
        return message, details
    for prefix, message in _KNOWN_PREFIXES:
        if template.startswith(prefix) and template != prefix:
            return message, {"text": template}
    return None


def _safe_message(record: logging.LogRecord) -> str:
    try:
        return record.getMessage()
    except Exception:
        return str(record.msg)


def _field_value(field: str, value: Any) -> Any:
    """The value of an allowed extra field in its ECS type, or None to leave it out."""
    if value is None:
        return None
    if field in _INT_FIELDS:
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    if field == "user.roles":
        roles = [value] if isinstance(value, str) else value
        return [str(role) for role in roles] if isinstance(roles, list | tuple) else None
    if field == "event.outcome":
        return value if value in OUTCOMES else None
    return str(value)


def _plain(value: Any) -> Any:
    """A JSON value for ``details`` (ECS ``flattened``): scalars as they are, mappings and
    sequences of them nested, anything else as its text."""
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return str(value)


class DroppingQueueHandler(logging.handlers.QueueHandler):
    """Formats in the caller (to capture the trace and sim time), never blocks."""

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            LOG_RECORDS_DROPPED.inc()

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        prepared = logging.makeLogRecord({"msg": self.format(record), "levelno": record.levelno})
        return prepared

    def emit(self, record: logging.LogRecord) -> None:
        ids = tracing.current_ids()
        if ids is not None:
            record.trace_ids = ids
        try:
            self.enqueue(self.prepare(record))
        except Exception:
            self.handleError(record)


class _LineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return record.getMessage()


_listener: logging.handlers.QueueListener | None = None


def configure_logging(
    *,
    service_name: str,
    service_version: str,
    environment: str,
    level: str = "INFO",
    sim_time: Callable[[], datetime | None] | None = None,
    stream: Any = None,
    queue_size: int = QUEUE_SIZE,
) -> logging.handlers.QueueListener:
    """Send every log record, uvicorn's included, through the ECS queue to stdout."""
    global _listener  # noqa: PLW0603 - one log pipeline per process
    stop_logging()
    log_queue: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=queue_size)
    handler = DroppingQueueHandler(log_queue)
    handler.setFormatter(
        EcsFormatter(
            service_name=service_name,
            service_version=service_version,
            environment=environment,
            sim_time=sim_time,
        )
    )
    out = logging.StreamHandler(stream or sys.stdout)
    out.setFormatter(_LineFormatter())
    listener = logging.handlers.QueueListener(log_queue, out)
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # aiokafka logs every reconnect attempt as an error; outages are reported by readiness.
    logging.getLogger("aiokafka").setLevel(logging.CRITICAL)
    listener.start()
    _listener = listener
    return listener


def stop_logging() -> None:
    """Flush the queue and stop the writer thread."""
    global _listener  # noqa: PLW0603 - one log pipeline per process
    if _listener is not None:
        _listener.stop()
        _listener = None
