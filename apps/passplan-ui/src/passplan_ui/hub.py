"""Server-sent events to the browsers (design.md §7.1, REQ-053).

Every open page holds one ``GET /events`` stream. When a fragment's data changes, the
consumers call :meth:`Hub.send` with the fragment's event name; every stream gets
``event: <name>`` and the page's HTMX elements that listen for it reload that fragment.
Event names: ``contacts-active``, ``contact-{contact_id}``, ``alerts``, ``header``,
``clock``, ``upcoming``, ``spacecraft-{scid}``, ``spacecraft-list``, ``forecast-{scid}``,
and ``timeline``, sent with any of these that changes a contact, a forecast or a
spacecraft's mode: the contact timeline (REQ-066) reloads its one table on it, at most once a
second.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable

TIMELINE = "timeline"
TIMELINE_SOURCES = ("contacts-active", "upcoming", "contact-", "forecast-", "spacecraft-")
"""Names whose change the timeline shows (``spacecraft-list`` too: it starts with
``spacecraft-``)."""
HEARTBEAT_S = 15.0
QUEUE_SIZE = 256
POLL_S = 0.5
"""How often a stream checks whether the application is shutting down."""


class Hub:
    """Fans event names out to every open stream. A component: :meth:`stop` ends them."""

    name = "sse-hub"

    def __init__(self) -> None:
        self._streams: set[asyncio.Queue[str | None]] = set()
        self.closed = False

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self.closed = True
        for queue in list(self._streams):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)

    async def check(self) -> bool:
        return True

    @property
    def streams(self) -> int:
        return len(self._streams)

    def send(self, *names: str) -> None:
        """Tell every stream that these fragments changed. A stream that has fallen far
        behind loses events; its page catches up when it next reloads."""
        if any(name.startswith(TIMELINE_SOURCES) for name in names):
            names = (*names, TIMELINE)
        for queue in list(self._streams):
            for name in names:
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(name)

    async def stream(
        self,
        stopping: Callable[[], bool],
        *,
        heartbeat_s: float = HEARTBEAT_S,
        poll_s: float = POLL_S,
    ) -> AsyncIterator[str]:
        """One browser's stream, as ``text/event-stream`` chunks. It ends when the hub stops
        or ``stopping()`` turns true (SIGTERM), so a shutdown isn't held up by it."""
        queue: asyncio.Queue[str | None] = asyncio.Queue(QUEUE_SIZE)
        self._streams.add(queue)
        try:
            yield "retry: 1000\n: connected\n\n"
            idle = 0.0
            while not self.closed and not stopping():
                try:
                    name = await asyncio.wait_for(queue.get(), timeout=poll_s)
                except TimeoutError:
                    idle += poll_s
                    if idle >= heartbeat_s:
                        idle = 0.0
                        yield ": keep-alive\n\n"
                    continue
                if name is None:
                    break
                idle = 0.0
                yield f"event: {name}\ndata: {name}\n\n"
        finally:
            self._streams.discard(queue)
