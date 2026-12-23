"""PostgreSQL for the applications that own a database (ADR 0006, ADR 0010).

SQLAlchemy 2 async with asyncpg. On start, connects in the background with backoff and
jitter, then applies the application's Alembic migrations; it isn't ready until both have
succeeded. Import this module only in applications installed with ``service-kit[postgres]``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from service_kit import actions
from service_kit.backoff import retry_until_started
from service_kit.settings import PostgresSettings

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 2.0


def database_url(settings: PostgresSettings) -> URL:
    """The asyncpg URL. It holds the password: never log it."""
    return URL.create(
        "postgresql+asyncpg",
        username=settings.user,
        password=settings.password.get_secret_value() if settings.password else None,
        host=settings.host,
        port=settings.port,
        database=settings.database,
    )


def alembic_config(script_location: str, url: URL) -> Config:
    """An Alembic configuration without an ini file."""
    config = Config()
    config.set_main_option("script_location", script_location)
    config.attributes["url"] = url
    return config


class Database:
    """The application's database: engine, migrations and readiness."""

    name = "postgres"

    def __init__(self, settings: PostgresSettings, *, migrations: str | None = None) -> None:
        self._url = database_url(settings)
        self._migrations = migrations
        self.engine: AsyncEngine = create_async_engine(
            self._url,
            pool_size=5,
            max_overflow=0,
            pool_pre_ping=True,
            # Statement parameters hold event bodies and argument values: keep them out of
            # exception texts, and so out of the logs (logging.md §3).
            hide_parameters=True,
            pool_recycle=300,
            connect_args={"timeout": CONNECT_TIMEOUT_S, "command_timeout": 5},
        )
        self.migrated = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._prepare(), name="postgres")

    async def _prepare(self) -> None:
        await retry_until_started("postgres", self._ping)
        if self._migrations is not None:
            await retry_until_started("postgres-migrations", self._migrate)
        self.migrated.set()

    async def _ping(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def _migrate(self) -> None:
        assert self._migrations is not None
        config = alembic_config(self._migrations, self._url)
        await asyncio.to_thread(command.upgrade, config, "head")
        log.info(
            "Migrations applied",
            extra={"event.action": actions.MIGRATIONS_APPLIED, "event.outcome": "success"},
        )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self.engine.dispose()

    async def check(self) -> bool:
        if not self.migrated.is_set():
            return False
        await self._ping()
        return True
