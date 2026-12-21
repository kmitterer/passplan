"""``Idempotency-Key`` for requests that change something (design.md §2.3).

A repeated key with the same request replays the first response; the same key with another
request is refused with 422. The cache is in memory and bounded: a key is honoured for as
long as the process runs and the key is among the most recent ones.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from typing import Any

from service_kit.problem import ProblemError

IDEMPOTENCY_CACHE_SIZE = 1024
KEY_MAX_LENGTH = 128


def fingerprint(*parts: Any) -> str:
    """A stable hash of a request: its route, path parameters and body."""
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


class IdempotencyCache:
    """Replays the response to a repeated ``Idempotency-Key``."""

    def __init__(self, size: int = IDEMPOTENCY_CACHE_SIZE) -> None:
        self._size = size
        self._entries: OrderedDict[str, tuple[str, int, Any]] = OrderedDict()

    def get(self, key: str, request_fingerprint: str) -> tuple[int, Any] | None:
        """The ``(status, body)`` first answered for ``key``, or ``None`` if it is new."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry[0] != request_fingerprint:
            raise ProblemError(
                422, "idempotency-key-reused", "This Idempotency-Key was used with another request"
            )
        return entry[1], entry[2]

    def put(self, key: str, request_fingerprint: str, status: int, body: Any) -> None:
        self._entries[key] = (request_fingerprint, status, body)
        self._entries.move_to_end(key)
        while len(self._entries) > self._size:
            self._entries.popitem(last=False)
