"""passplan-executive's read API, as passplan-ui uses it (design.md §4.8, §7).

Plain ``urllib`` in a worker thread, like passplan-executive's own calls to command-control:
no extra HTTP dependency. Every connect and read times out after 2 s (real), and the reads,
which are idempotent, are tried 3 times with backoff and jitter (design.md §8).
"""

from __future__ import annotations

import asyncio
import json
import random
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol

from contracts import format_time

TIMEOUT_S = 2.0
ATTEMPTS = 3
BACKOFF_S = 0.2


class ExecutiveError(Exception):
    """passplan-executive didn't answer, or answered with an error."""


class NotFoundError(ExecutiveError):
    """404: the contact or spacecraft doesn't exist (any more)."""


class Executive(Protocol):
    """What passplan-ui reads from passplan-executive."""

    async def contacts(
        self,
        *,
        view: str | None = None,
        scid: str | None = None,
        from_: datetime | None = None,
        to: datetime | None = None,
        user: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]: ...

    async def contact(
        self, contact_id: str, *, user: Mapping[str, str] | None = None
    ) -> dict[str, Any]: ...

    async def spacecraft(self) -> list[dict[str, Any]]: ...

    async def forecast(
        self, scid: str, *, user: Mapping[str, str] | None = None
    ) -> dict[str, Any]: ...


class HttpExecutive:
    """:class:`Executive` over HTTP at ``base_url``."""

    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    async def contacts(
        self,
        *,
        view: str | None = None,
        scid: str | None = None,
        from_: datetime | None = None,
        to: datetime | None = None,
        user: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        query: dict[str, str] = {}
        if view:
            query["view"] = view
        if scid:
            query["scid"] = scid
        if from_ is not None:
            query["from"] = format_time(from_)
        if to is not None:
            query["to"] = format_time(to)
        body = await self._get("/v1/contacts", query, user)
        found: list[dict[str, Any]] = body["contacts"]
        return found

    async def contact(
        self, contact_id: str, *, user: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        return await self._get(f"/v1/contacts/{_quote(contact_id)}", {}, user)

    async def spacecraft(self) -> list[dict[str, Any]]:
        body = await self._get("/v1/spacecraft", {}, None)
        found: list[dict[str, Any]] = body["spacecraft"]
        return found

    async def forecast(self, scid: str, *, user: Mapping[str, str] | None = None) -> dict[str, Any]:
        return await self._get(f"/v1/spacecraft/{_quote(scid)}/forecast", {}, user)

    async def _get(
        self, path: str, query: Mapping[str, str], user: Mapping[str, str] | None
    ) -> dict[str, Any]:
        url = self._base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Accept": "application/json", **(user or {})}
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await asyncio.to_thread(_fetch, url, headers)
            except NotFoundError:
                raise
            except ExecutiveError:
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(BACKOFF_S * attempt * (1 + random.random()))
        raise AssertionError("unreachable")  # pragma: no cover


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _fetch(url: str, headers: Mapping[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            body: dict[str, Any] = json.loads(response.read())
            return body
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise NotFoundError(path_of(url)) from exc
        raise ExecutiveError(f"{exc.code} from {path_of(url)}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ExecutiveError(f"no answer from {path_of(url)}") from exc


def path_of(url: str) -> str:
    """The path of ``url``, for messages (never the query)."""
    return urllib.parse.urlsplit(url).path
