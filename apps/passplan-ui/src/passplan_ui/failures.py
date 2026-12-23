"""Log fields for a failure (logging.md §3.4, issue #41).

``event.reason`` is a short code saying what failed; the error's own text goes in
``details.reason``, never in ``event.reason``.
"""

from __future__ import annotations

from typing import Any

from redis.exceptions import RedisError

from passplan_ui.executive import ExecutiveError, NotFoundError
from passplan_ui.upstream import UpstreamError

REDIS_ERROR = "redis-error"
EXECUTIVE_NOT_FOUND = "not-found"
EXECUTIVE_UNAVAILABLE = "executive-unavailable"
UPSTREAM_REFUSED = "upstream-refused"
UPSTREAM_UNAVAILABLE = "upstream-unavailable"
CONNECTION_FAILED = "connection-failed"
ANSWER_INVALID = "answer-invalid"


def reason_code(exc: BaseException) -> str:
    """The ``event.reason`` code of an error."""
    if isinstance(exc, RedisError):
        return REDIS_ERROR
    if isinstance(exc, NotFoundError):
        return EXECUTIVE_NOT_FOUND
    if isinstance(exc, ExecutiveError):
        return EXECUTIVE_UNAVAILABLE
    if isinstance(exc, UpstreamError):
        return UPSTREAM_UNAVAILABLE if exc.status >= 500 else UPSTREAM_REFUSED
    if isinstance(exc, OSError):
        return CONNECTION_FAILED
    return ANSWER_INVALID


def failure(exc: BaseException, **details: Any) -> dict[str, Any]:
    """``event.outcome``, ``event.reason`` and ``details.reason`` for a failure; ``details``
    adds context that isn't an ID (``labels`` hold IDs only), such as the operator action."""
    return {
        "event.outcome": "failure",
        "event.reason": reason_code(exc),
        "details": {**details, "reason": str(exc)},
    }
