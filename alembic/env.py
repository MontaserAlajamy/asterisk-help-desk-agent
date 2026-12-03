"""Async Alembic environment.

Two ways in:
- CLI (`alembic upgrade head`): builds an async engine from DATABASE_URL (helpdesk.config.Settings, same as the app).
- Embedded (`helpdesk.migrate.migrate`, used at app start and in tests): the caller hands over an open connection in
  `config.attributes["connection"]`, so migrations run inside the app's own event loop.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from helpdesk.config import Settings
from helpdesk.db import Base

config = context.config
target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """The pgvector HNSW index exists on Postgres only."""
    if type_ == "index" and name == "ix_runbooks_embedding_hnsw":
        return context.get_context().dialect.name == "postgresql"
    return True


def _url() -> str:
    return config.attributes.get("url") or Settings.from_env().database_url


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_object=include_object,
                      compare_type=True, render_as_batch=connection.dialect.name == "sqlite")
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(_url(), poolclass=pool.NullPool)
    async with engine.connect() as conn:
        await conn.run_sync(_run)
    await engine.dispose()


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True, include_object=include_object,
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


if (existing := config.attributes.get("connection")) is not None:
    _run(existing)
else:
    if config.config_file_name is not None:
        fileConfig(config.config_file_name, disable_existing_loggers=False)
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        asyncio.run(_run_async())
