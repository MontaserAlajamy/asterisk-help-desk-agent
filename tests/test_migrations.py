"""Alembic: upgrade head matches the models (no drift), downgrade/upgrade round-trips, old databases are adopted."""

from __future__ import annotations

import os

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from helpdesk.db import Base, make_engine
from helpdesk.migrate import downgrade, migrate

PG_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(params=["sqlite"] + (["postgres"] if PG_URL else []))
async def engine(request, tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path}/m.db" if request.param == "sqlite" else PG_URL)
    await _wipe(engine)
    yield engine
    await _wipe(engine)
    await engine.dispose()


async def _wipe(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


async def _drift(engine):
    def diff(conn):
        return compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)

    async with engine.connect() as conn:
        return await conn.run_sync(diff)


async def test_upgrade_head_matches_models(engine):
    await migrate(engine)
    drift = await _drift(engine)
    if engine.dialect.name != "postgresql":  # HNSW exists only in the Postgres schema; SQLite models skip it via ddl_if
        drift = [d for d in drift if not (d[0] == "add_index" and d[1].name == "ix_runbooks_embedding_hnsw")]
    assert drift == []


async def test_downgrade_base_then_upgrade_head(engine):
    await migrate(engine)
    await downgrade(engine, "base")
    async with engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    assert tables <= {"alembic_version"}
    await migrate(engine)
    async with engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    assert {"tickets", "runbooks", "pending_actions", "agent_runs", "tool_calls"} <= tables


async def test_indexes_exist(engine):
    await migrate(engine)
    async with engine.connect() as conn:
        tickets = {i["name"] for i in await conn.run_sync(lambda c: inspect(c).get_indexes("tickets"))}
        actions = {i["name"] for i in await conn.run_sync(lambda c: inspect(c).get_indexes("pending_actions"))}
    assert "ix_tickets_owner_status_channel" in tickets and "ix_tickets_owner" not in tickets
    assert "ix_pending_actions_owner_status" in actions


async def test_pre_alembic_database_is_adopted(engine):
    """A database made by create_schema() (no alembic_version table) is stamped and upgraded, data kept."""
    await migrate(engine, "0001")  # the pre-Alembic schema: same tables as 0001
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE alembic_version"))
        await conn.execute(text("INSERT INTO tickets (title, description, priority, category, status,"
                                " created_at, channel)"
                                " VALUES ('t', 'd', 'low', 'other', 'open', CURRENT_TIMESTAMP, 'chat')"))
    await migrate(engine)
    async with engine.connect() as conn:
        n = (await conn.execute(text("SELECT count(*) FROM tickets"))).scalar_one()
        ver = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert n == 1 and ver == "0003"
