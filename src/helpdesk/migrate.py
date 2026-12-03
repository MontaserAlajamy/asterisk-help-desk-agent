"""Run Alembic migrations from inside the app's event loop (no second loop, no subprocess)."""

from __future__ import annotations

import asyncio
import weakref
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from .db import _add_missing_columns

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "0001"  # the schema create_schema() produced before Alembic


def alembic_config(connection: Connection | None = None, url: str | None = None) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    if connection is not None:
        cfg.attributes["connection"] = connection
    if url is not None:
        cfg.attributes["url"] = url
    return cfg


def _run(conn: Connection, action: str, revision: str) -> None:
    cfg = alembic_config(connection=conn)
    insp = inspect(conn)
    unversioned = not insp.has_table("alembic_version") or not conn.execute(
        text("SELECT 1 FROM alembic_version LIMIT 1")).first()
    if action == "upgrade" and insp.has_table("tickets") and unversioned:
        # a database made by the old create_schema(): bring its columns up to the baseline, then adopt it
        _add_missing_columns(conn)
        command.stamp(cfg, BASELINE)
    getattr(command, action)(cfg, revision)


# Alembic keeps its migration context in module globals: two migrations in one process (the evals run tasks
# concurrently) must not interleave at an await point.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


async def migrate(engine: AsyncEngine, revision: str = "head") -> None:
    """Upgrade to `revision`. Databases created before Alembic are stamped at the baseline first."""
    async with _lock(), engine.begin() as conn:
        await conn.run_sync(_run, "upgrade", revision)


async def downgrade(engine: AsyncEngine, revision: str = "base") -> None:
    async with _lock(), engine.begin() as conn:
        await conn.run_sync(_run, "downgrade", revision)
