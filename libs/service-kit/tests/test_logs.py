from __future__ import annotations

import io
import json
import logging
import queue
from datetime import UTC, datetime

import pytest
from opentelemetry import trace
from service_kit import logs, tracing
from service_kit.metrics import LOG_RECORDS_DROPPED

pytestmark = pytest.mark.req("REQ-905")

ALLOWED_TOP_LEVEL = {
    "@timestamp",
    "ecs.version",
    "sim.time",
    "log.level",
    "log.logger",
    "message",
    "service.name",
    "service.version",
    "service.environment",
    "trace.id",
    "span.id",
    "event.action",
    "event.outcome",
    "event.reason",
    "event.duration",
    "http.request.method",
    "http.response.status_code",
    "url.path",
    "error.type",
    "error.message",
    "error.stack_trace",
    "user.name",
    "user.roles",
    "labels",
    "details",
}


def formatter(sim: datetime | None = None) -> logs.EcsFormatter:
    return logs.EcsFormatter(
        service_name="ground",
        service_version="0.1.0",
        environment="demo",
        sim_time=lambda: sim,
    )


def record(
    level: int = logging.INFO, msg: str = "Contact started", **extra: object
) -> logging.LogRecord:
    rec = logging.LogRecord("ground.app", level, __file__, 1, msg, None, None)
    for key, value in extra.items():
        setattr(rec, key, value)
    return rec


def render(rec: logging.LogRecord, sim: datetime | None = None) -> dict[str, object]:
    line = formatter(sim).format(rec)
    assert "\n" not in line
    parsed = json.loads(line)
    assert isinstance(parsed, dict)
    return parsed


def test_only_logging_md_fields() -> None:
    out = render(
        record(
            **{
                "event.action": "contact-started",
                "event.outcome": "success",
                "labels": {"scid": 42, "contact_id": "c-0000000000000001", "password": "x"},
                "details": {"attempt": 2},
                "password": "hunter2",
                "connection_string": "postgresql://u:p@h/db",
                "process": 99,
            }
        )
    )
    assert set(out) <= ALLOWED_TOP_LEVEL
    assert out["labels"] == {"scid": "42", "contact_id": "c-0000000000000001"}
    assert out["details"] == {"attempt": 2}
    assert "hunter2" not in json.dumps(out)
    assert out["ecs.version"] == "8.11.0"
    assert out["service.name"] == "ground"
    assert out["log.logger"] == "ground.app"
    assert out["message"] == "Contact started"
    assert str(out["@timestamp"]).endswith("Z")


@pytest.mark.parametrize(
    ("level", "name"),
    [
        (logging.DEBUG, "debug"),
        (logging.INFO, "info"),
        (logging.WARNING, "warn"),
        (logging.ERROR, "error"),
        (logging.CRITICAL, "error"),
    ],
)
def test_levels(level: int, name: str) -> None:
    assert render(record(level))["log.level"] == name


def test_sim_time_once_known() -> None:
    assert "sim.time" not in render(record())
    sim = datetime(2027, 1, 4, 0, 0, 1, 500000, tzinfo=UTC)
    assert render(record(), sim)["sim.time"] == "2027-01-04T00:00:01.500Z"


def test_field_types() -> None:
    out = render(
        record(
            **{
                "event.duration": 1500,
                "http.response.status_code": 200,
                "http.request.method": "GET",
                "user.roles": "operator",
                "event.outcome": "sideways",
            }
        )
    )
    assert out["event.duration"] == 1500
    assert out["http.response.status_code"] == 200
    assert out["user.roles"] == ["operator"]
    assert "event.outcome" not in out  # only success, failure, unknown


def test_exception_is_one_entry() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "Failed", None, sys.exc_info())
    out = render(rec)
    assert out["error.type"] == "ValueError"
    assert out["error.message"] == "boom"
    assert "Traceback" in str(out["error.stack_trace"])


def test_queue_handler_drops_when_full_and_counts() -> None:
    q: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=1)
    handler = logs.DroppingQueueHandler(q)
    handler.setFormatter(formatter())
    before = LOG_RECORDS_DROPPED._value.get()
    handler.emit(record())
    handler.emit(record())
    handler.emit(record())
    assert q.qsize() == 1
    assert LOG_RECORDS_DROPPED._value.get() == before + 2


def test_trace_ids_from_current_span() -> None:
    tracing.setup_tracing("ground", "0.1.0")
    q: queue.Queue[logging.LogRecord] = queue.Queue()
    handler = logs.DroppingQueueHandler(q)
    handler.setFormatter(formatter())
    with tracing.tracer().start_as_current_span("x") as span:
        handler.emit(record())
        ctx = span.get_span_context()
    out = json.loads(q.get_nowait().getMessage())
    assert out["trace.id"] == f"{ctx.trace_id:032x}"
    assert out["span.id"] == f"{ctx.span_id:016x}"
    assert trace.get_current_span().get_span_context().is_valid is False


def test_configure_logging_writes_json_lines() -> None:
    stream = io.StringIO()
    logs.configure_logging(
        service_name="ground", service_version="0.1.0", environment="demo", stream=stream
    )
    try:
        logging.getLogger("uvicorn.error").info("Started server process [%d]", 7)
        logging.getLogger("ground").warning("Event ignored", extra={"event.reason": "bad"})
    finally:
        logs.stop_logging()
        logging.getLogger().handlers.clear()
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [line["log.logger"] for line in lines] == ["uvicorn.error", "ground"]
    assert lines[1]["log.level"] == "warn"
    assert lines[1]["event.reason"] == "bad"


@pytest.mark.parametrize(
    ("template", "args", "message", "details"),
    [
        ("Started server process [%d]", (1,), "Server process started", None),
        ("Finished server process [%d]", (1,), "Server process finished", None),
        (
            "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)",
            ("http", "0.0.0.0", 8080),
            "Server listening",
            {"scheme": "http", "host": "0.0.0.0", "port": 8080},
        ),
        ("Lame duck for %d seconds", (3,), "Draining before shutdown", {"drain_s": 3}),
        (
            "Something new [%s] happened to %d",
            ("x", 2),
            "Something new happened to",
            {"text": "Something new [x] happened to 2"},
        ),
        ("Shutting down", (), "Shutting down", None),
    ],
)
def test_uvicorn_messages_are_constant(
    template: str, args: tuple[object, ...], message: str, details: dict[str, object] | None
) -> None:
    rec = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, template, args, None)
    out = render(rec)
    assert out["message"] == message
    assert out.get("details") == details
    assert set(out) <= ALLOWED_TOP_LEVEL


def test_other_loggers_keep_their_message() -> None:
    rec = logging.LogRecord("ground", logging.INFO, __file__, 1, "Started [%d]", (1,), None)
    assert render(rec)["message"] == "Started [1]"


@pytest.mark.parametrize(
    ("logger", "template", "args", "message", "details"),
    [
        (
            "alembic.runtime.migration",
            "Context impl %s.",
            ("PostgresqlImpl",),
            "Migration context ready",
            {"impl": "PostgresqlImpl"},
        ),
        (
            "alembic.runtime.migration",
            "Will assume %s DDL.",
            ("transactional",),
            "Migration DDL mode chosen",
            {"ddl": "transactional"},
        ),
        (
            "alembic.runtime.migration",
            "Running %s",
            ("upgrade  -> 0001, Outbox and inbox",),
            "Migration step running",
            {"step": "upgrade  -> 0001, Outbox and inbox"},
        ),
        (
            "uvicorn.error",
            'Error loading ASGI app. Could not import module "x".',
            (),
            "Error loading ASGI app",
            {"text": 'Error loading ASGI app. Could not import module "x".'},
        ),
        (
            "aiokafka.consumer",
            "Unknown %s with %d parts",
            ("thing", 3),
            "Unknown with parts",
            {"text": "Unknown thing with 3 parts"},
        ),
    ],
)
def test_library_messages_are_constant(
    logger: str,
    template: str,
    args: tuple[object, ...],
    message: str,
    details: dict[str, object] | None,
) -> None:
    """Issue #7: every logger that isn't ours, not only uvicorn's."""
    rec = logging.LogRecord(logger, logging.INFO, __file__, 1, template, args, None)
    out = render(rec)
    assert out["message"] == message
    assert out.get("details") == details


def test_library_logging_an_exception_object_gets_a_constant_message() -> None:
    rec = logging.LogRecord(
        "uvicorn.error", logging.ERROR, __file__, 1, OSError("port 8080 in use"), (), None
    )
    out = render(rec)
    assert out["message"] == "Library error"
    assert out["details"] == {"text": "port 8080 in use"}


def test_own_packages_keep_their_message() -> None:
    for name in ("service_kit.http", "passplan_administrator.catalog", "mission_planning"):
        rec = logging.LogRecord(name, logging.INFO, __file__, 1, "Started [%d]", (1,), None)
        assert render(rec)["message"] == "Started [1]"
