"""HTTP access to the applications on their 127.0.0.1 host ports (design.md §10.1)."""

from __future__ import annotations

import time
from collections.abc import Iterable

import httpx

from support import config


def client(app: str) -> httpx.Client:
    return httpx.Client(base_url=config.base_url(app), timeout=config.HTTP_TIMEOUT_S)


def status(app: str, path: str) -> int | None:
    """Status code of GET path, or None if the application didn't answer."""
    try:
        with client(app) as c:
            return c.get(path).status_code
    except httpx.HTTPError:
        return None


def wait_until_ready(
    apps: Iterable[str], timeout: float = config.READY_WAIT_S
) -> dict[str, int | None]:
    """Wait until every app's /readyz is 200. Returns the last status of each app."""
    apps = list(apps)
    deadline = time.monotonic() + timeout
    last: dict[str, int | None] = {}
    while True:
        last = {app: status(app, "/readyz") for app in apps}
        if all(code == 200 for code in last.values()):
            return last
        if time.monotonic() > deadline:
            return last
        time.sleep(0.5)


def all_ready(statuses: dict[str, int | None]) -> bool:
    return all(code == 200 for code in statuses.values())
