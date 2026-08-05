"""Fixtures for the integration tier: a real Postgres via testcontainers.

Requires Docker (present on the GitHub-hosted CI runners; these tests are
marked ``integration`` and excluded from the default offline run). The
testcontainers import is lazy — inside the fixture — so that collecting
these modules in a unit-only run (where testcontainers isn't installed)
does not fail.
"""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

import sentinel.db as sentinel_db
from sentinel.db.engine import create_session_factory

MIGRATIONS_DIR = Path(sentinel_db.__file__).parent / "migrations"


def alembic_config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    from testcontainers.postgres import PostgresContainer

    # driver="psycopg" -> postgresql+psycopg:// (the v3 driver this project
    # standardises on, usable by both the sync Alembic run and the async ORM).
    with PostgresContainer("postgres:16", driver="psycopg") as postgres:
        yield postgres.get_connection_url()


@pytest.fixture
def migration_config(postgres_url: str) -> Config:
    """An Alembic config pointed at the test database. Shared via a fixture
    (not a cross-module import from conftest, which pytest can't resolve)."""

    return alembic_config(postgres_url)


@pytest.fixture
async def migrated_async_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """Apply the migration, hand back an async engine, tear back down to base
    so each test starts from a clean schema."""

    cfg = alembic_config(postgres_url)
    command.upgrade(cfg, "head")
    engine = create_async_engine(postgres_url)
    try:
        yield engine
    finally:
        await engine.dispose()
        command.downgrade(cfg, "base")


@pytest.fixture
async def db_session(migrated_async_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """An AsyncSession built the way production does — via the shared session
    factory (expire_on_commit=False), so committed ORM objects stay readable
    without a sync lazy-reload (which would raise MissingGreenlet)."""

    factory = create_session_factory(migrated_async_engine)
    async with factory() as session:
        yield session
