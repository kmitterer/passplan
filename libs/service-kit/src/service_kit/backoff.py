"""Exponential backoff with full jitter, for reconnecting to Kafka, Redis and PostgreSQL."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Iterator

from service_kit import actions

log = logging.getLogger(__name__)


def backoff_delays(
    initial_s: float = 0.5,
    maximum_s: float = 15.0,
    factor: float = 2.0,
    rng: random.Random | None = None,
) -> Iterator[float]:
    """Endless delays: attempt *n* waits a random time in ``[0, min(max, initial * factor**n)]``.

    Full jitter keeps many clients from retrying in step after an outage.
    """
    generator = rng or random.Random()
    ceiling = initial_s
    while True:
        yield generator.uniform(0, ceiling)
        ceiling = min(maximum_s, ceiling * factor)


async def retry_with_backoff[T](name: str, operation: Callable[[], Awaitable[T]]) -> T:
    """Call ``operation`` until it succeeds, waiting with exponential backoff and full jitter.

    The first failure is logged as a warning, later ones as debug; success as info.
    """
    attempt = 0
    for delay in backoff_delays():
        try:
            result = await operation()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            attempt += 1
            log.log(
                logging.WARNING if attempt == 1 else logging.DEBUG,
                "Dependency not reachable, retrying",
                extra={
                    "event.action": actions.DEPENDENCY_UNAVAILABLE,
                    "event.outcome": "failure",
                    "details": {
                        "dependency": name,
                        "attempt": attempt,
                        "error": type(exc).__name__,
                    },
                },
            )
            await asyncio.sleep(delay)
        else:
            log.info(
                "Dependency connected",
                extra={
                    "event.action": actions.DEPENDENCY_CONNECTED,
                    "event.outcome": "success",
                    "details": {"dependency": name},
                },
            )
            return result
    raise AssertionError("unreachable")  # pragma: no cover - backoff_delays is endless


async def retry_until_started(name: str, start: Callable[[], Awaitable[None]]) -> None:
    """:func:`retry_with_backoff` for an operation without a result."""
    await retry_with_backoff(name, start)


async def retrying[T](name: str, operation: Callable[[], Awaitable[T]]) -> T:
    """Run ``operation``; only after a failure retry it with backoff (and log)."""
    try:
        return await operation()
    except asyncio.CancelledError:
        raise
    except Exception:
        return await retry_with_backoff(name, operation)
