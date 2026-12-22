"""The service runtime: components, readiness, shutdown state (REQ-901 to REQ-903).

An application is a set of :class:`Component` s (Kafka, Redis, PostgreSQL, the clock
follower, its own workers). Each starts in the background, so the process serves
``/healthz`` at once even when a dependency is down, and reconnects with backoff. The
readiness loop checks every component every ``readiness_interval_s`` (real) and caches
the result that ``/readyz`` serves.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from simclock import SimClock

from service_kit import actions
from service_kit.loop_lag import watch_loop_lag
from service_kit.metrics import DEPENDENCY_UP, HTTP_IN_FLIGHT
from service_kit.settings import Settings

log = logging.getLogger(__name__)

CHECK_TIMEOUT_S = 2.0


class Component(Protocol):
    """A part of an application with a lifecycle and a readiness check."""

    name: str

    async def start(self) -> None:
        """Start without blocking on dependencies: connect in a background task."""
        ...

    async def stop(self) -> None:
        """Stop and release resources."""
        ...

    async def check(self) -> bool:
        """True when this component can serve: its dependency is reachable."""
        ...


class ServiceRuntime:
    """Holds what an application shares: settings, clock, components, readiness, shutdown."""

    def __init__(self, settings: Settings, *, clock: SimClock | None = None) -> None:
        self.settings = settings
        self.clock = clock or SimClock()
        self.components: list[Component] = []
        self.extra_checks: dict[str, Callable[[], Awaitable[bool] | bool]] = {
            "clock": lambda: self.clock.known
        }
        self.checks: dict[str, bool] = {}
        self.shutting_down = False
        self.in_flight = 0
        self._readiness_task: asyncio.Task[None] | None = None
        self._lag_task: asyncio.Task[None] | None = None
        self._checked = asyncio.Event()

    def add[C: Component](self, component: C) -> C:
        """Register a component; it starts in order and stops in reverse order."""
        self.components.append(component)
        return component

    def add_check(self, name: str, check: Callable[[], Awaitable[bool] | bool]) -> None:
        """Register a readiness check that isn't a component."""
        self.extra_checks[name] = check

    # ---------------------------------------------------------------- lifecycle

    async def startup(self) -> None:
        self.shutting_down = False
        self._lag_task = asyncio.create_task(watch_loop_lag(), name="loop-lag")
        for component in self.components:
            await component.start()
        self._readiness_task = asyncio.create_task(self._readiness_loop(), name="readiness")
        log.info(
            "Service started",
            extra={"event.action": actions.SERVICE_STARTED, "event.outcome": "success"},
        )

    async def shutdown(self) -> None:
        self.shutting_down = True
        for task in (self._readiness_task, self._lag_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        for component in reversed(self.components):
            try:
                await component.stop()
            except Exception:
                log.exception(
                    "Component did not stop cleanly",
                    extra={"details": {"component": component.name}},
                )
        log.info(
            "Service stopped",
            extra={"event.action": actions.SERVICE_STOPPED, "event.outcome": "success"},
        )

    def begin_shutdown(self) -> None:
        """SIGTERM: report not-ready at once and refuse new work."""
        if not self.shutting_down:
            self.shutting_down = True
            log.info("Shutdown requested", extra={"event.action": actions.SHUTDOWN_REQUESTED})

    # ---------------------------------------------------------------- in-flight requests

    def request_started(self) -> None:
        self.in_flight += 1
        HTTP_IN_FLIGHT.inc()

    def request_finished(self) -> None:
        self.in_flight -= 1
        HTTP_IN_FLIGHT.dec()

    # ---------------------------------------------------------------- readiness

    def ready(self) -> bool:
        """True when every check passed last time and no shutdown is under way."""
        if self.shutting_down or not self.checks:
            return False
        return all(self.checks.values())

    async def check_now(self) -> dict[str, bool]:
        """Run every readiness check now, each bounded by a real-time timeout."""
        names: list[str] = []
        calls: list[Awaitable[bool]] = []
        for component in self.components:
            names.append(component.name)
            calls.append(_bounded(component.check))
        for name, check in self.extra_checks.items():
            names.append(name)
            calls.append(_bounded(check))
        results = await asyncio.gather(*calls)
        checks = dict(zip(names, results, strict=True))
        for name, ok in checks.items():
            previous = self.checks.get(name)
            DEPENDENCY_UP.labels(name).set(1 if ok else 0)
            if previous is not None and previous != ok:
                if ok:
                    log.info(
                        "Dependency available",
                        extra={
                            "event.action": actions.DEPENDENCY_AVAILABLE,
                            "details": {"dependency": name},
                        },
                    )
                else:
                    log.warning(
                        "Dependency unavailable",
                        extra={
                            "event.action": actions.DEPENDENCY_UNAVAILABLE,
                            "details": {"dependency": name},
                        },
                    )
        self.checks = checks
        self._checked.set()
        return checks

    async def _readiness_loop(self) -> None:
        while True:
            try:
                await self.check_now()
            except Exception:
                log.exception("Readiness check failed")
            await asyncio.sleep(self.settings.readiness_interval_s)


async def _bounded(check: Callable[[], Awaitable[bool] | bool]) -> bool:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            result = check()
            if not isinstance(result, bool):
                result = await result
            return bool(result)
    except Exception:
        return False
