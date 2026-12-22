"""Fetching and loading procedure scripts (design.md §6.3, ADR 0012).

The script comes from passplan-administrator's ``GET /v1/procedures/{id}/script``: 2 s to
connect, 5 s in all (real time), at most 3 attempts with backoff and jitter. Scripts are
not cached in v1. Python's own HTTP client is enough for one GET, so no HTTP library is
added to the image.

A script must define an integer ``STEPS`` >= 1 and ``async def run(ctx, args)``. It is
trusted content from the repository (ADR 0012), run in command-control's process.
"""

from __future__ import annotations

import asyncio
import inspect
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from service_kit.backoff import backoff_delays

CONNECT_TIMEOUT_S = 2.0
TOTAL_TIMEOUT_S = 5.0
ATTEMPTS = 3
MAX_SCRIPT_BYTES = 256 * 1024

RunFunction = Callable[[Any, dict[str, Any]], Awaitable[object]]


class ProcedureUnknownError(LookupError):
    """passplan-administrator answered 404."""


class ScriptUnavailableError(RuntimeError):
    """Any other failure to fetch the script."""


class ScriptInvalidError(ValueError):
    """The script doesn't define ``STEPS`` and ``run`` as required."""


@dataclass(frozen=True)
class Script:
    steps: int
    run: RunFunction


Fetcher = Callable[[str], Awaitable[bytes]]
"""``procedure_id -> script bytes``; raises the two errors above."""


class AdministratorClient:
    """Fetches scripts from passplan-administrator."""

    def __init__(
        self,
        base_url: str,
        *,
        attempts: int = ATTEMPTS,
        delays: Callable[[], Any] = lambda: backoff_delays(initial_s=0.2, maximum_s=1.0),
    ) -> None:
        self._base = base_url.rstrip("/")
        self._attempts = attempts
        self._delays = delays

    async def __call__(self, procedure_id: str) -> bytes:
        url = f"{self._base}/v1/procedures/{urllib.parse.quote(procedure_id, safe='')}/script"
        delays = iter(self._delays())
        for attempt in range(1, self._attempts + 1):
            try:
                async with asyncio.timeout(TOTAL_TIMEOUT_S):
                    return await asyncio.to_thread(_get, url)
            except ProcedureUnknownError:
                raise
            except (OSError, TimeoutError, ScriptUnavailableError) as exc:
                if attempt == self._attempts:
                    raise ScriptUnavailableError(type(exc).__name__) from exc
            await asyncio.sleep(next(delays))
        raise AssertionError("unreachable")  # pragma: no cover


def _get(url: str) -> bytes:
    """One GET. The socket timeout bounds the connect and every read."""
    request = urllib.request.Request(url, headers={"Accept": "text/x-python"})
    try:
        with urllib.request.urlopen(request, timeout=CONNECT_TIMEOUT_S) as response:
            body: bytes = response.read(MAX_SCRIPT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ProcedureUnknownError(url) from exc
        raise ScriptUnavailableError(str(exc.code)) from exc
    if len(body) > MAX_SCRIPT_BYTES:
        raise ScriptUnavailableError("script too large")
    return body


def load_script(source: bytes, procedure_id: str) -> Script:
    """Run the module code of ``source`` and check ``STEPS`` and ``run``."""
    namespace: dict[str, Any] = {"__name__": f"procedure_{procedure_id.replace('-', '_')}"}
    try:
        code = compile(source, f"<procedure {procedure_id}>", "exec")
        exec(code, namespace)
    except BaseException as exc:  # a script's SystemExit mustn't stop the service
        raise ScriptInvalidError(type(exc).__name__) from exc
    steps = namespace.get("STEPS")
    run = namespace.get("run")
    if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
        raise ScriptInvalidError("STEPS")
    if not inspect.iscoroutinefunction(run):
        raise ScriptInvalidError("run")
    try:
        inspect.signature(run).bind(None, {})
    except TypeError as exc:
        raise ScriptInvalidError("run signature") from exc
    return Script(steps=steps, run=run)
