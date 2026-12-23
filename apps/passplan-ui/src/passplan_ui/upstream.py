"""The operator's requests, as passplan-ui sends them to passplan-executive and
passplan-administrator (design.md §2.3, §4.9, §5.3).

Plain ``urllib`` in a worker thread, like the reads (:mod:`passplan_ui.executive`). A request
that changes something is sent once: the operator sees the answer and may send it again.
Every connect and read times out after 5 s (real).
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, Protocol

TIMEOUT_S = 5.0


class UpstreamError(Exception):
    """The application refused the request (``status`` 4xx or 5xx, ``detail`` from its
    problem document), or didn't answer (``status`` 502)."""

    def __init__(self, status: int, detail: str, code: str = "") -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code


class Upstream(Protocol):
    """One application's API for the operator's requests."""

    name: str

    async def call(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> Any:
        """The answer's JSON body (``None`` for 204). Raises :class:`UpstreamError`."""
        ...


class HttpUpstream:
    """:class:`Upstream` over HTTP at ``base_url``."""

    def __init__(self, name: str, base_url: str) -> None:
        self.name = name
        self._base = base_url.rstrip("/")

    async def call(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> Any:
        url = self._base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return await asyncio.to_thread(_send, self.name, method, url, dict(headers), body)


def quote(value: str) -> str:
    """One path segment."""
    return urllib.parse.quote(value, safe="")


def _send(
    name: str, method: str, url: str, headers: dict[str, str], body: Mapping[str, Any] | None
) -> Any:
    data = None
    headers = {"Accept": "application/json", **headers}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raise problem_error(exc.code, exc.read()) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise UpstreamError(502, f"{name} didn't answer") from exc


def problem_error(status: int, raw: bytes) -> UpstreamError:
    """An :class:`UpstreamError` from an error answer: its problem's ``detail`` (or
    ``title``), and the code from its ``type`` (``urn:passplan:problem:<code>``)."""
    try:
        problem = json.loads(raw)
    except ValueError:
        problem = None
    if not isinstance(problem, dict):
        return UpstreamError(status, f"HTTP {status}")
    detail = problem.get("detail")
    if not isinstance(detail, str) or not detail:
        title = problem.get("title")
        detail = title if isinstance(title, str) and title else f"HTTP {status}"
    kind = problem.get("type")
    code = kind.rsplit(":", 1)[-1] if isinstance(kind, str) and kind.startswith("urn:") else ""
    return UpstreamError(status, detail, code)
