"""Shared Alembic ``env.py`` logic for applications with a database.

An application's ``migrations/env.py`` calls :func:`run_migrations` with its metadata.
Alembic runs in a worker thread (see :class:`service_kit.postgres.Database`), so this
starts its own event loop.
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import MetaData, pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine


def run_migrations(target_metadata: MetaData | None = None) -> None:
    """Apply migrations online, against the URL that :class:`Database` put in the config."""
    config = context.config
    url = config.attributes["url"]

    def do_run(connection: Connection) -> None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()

    async def run() -> None:
        engine = create_async_engine(url, poolclass=pool.NullPool)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(do_run)
                await connection.commit()
        finally:
            await engine.dispose()

    asyncio.run(run())
