"""Fixtures for the RLS tier (ADR 0017 §6): a real Postgres (testcontainers)
migrated through 0006 so row-level security is live. Marked ``rls``; needs
Docker; excluded from the default run, opt-in via ``pytest -m rls`` (runs in CI).

Separate from the integration tier because these tests control ``app.tenant_id``
explicitly per connection to prove cross-tenant isolation — they must NOT inherit
the integration ``db_session`` fixture, which pins a single tenant.
"""

import secrets
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import sentinel.db as sentinel_db

MIGRATIONS_DIR = Path(sentinel_db.__file__).parent / "migrations"


def _alembic_config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16", driver="psycopg") as postgres:
        admin_url = postgres.get_connection_url()
        password = secrets.token_hex(24)
        admin_engine = create_engine(admin_url)
        try:
            with admin_engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE ROLE sentinel_rls_owner LOGIN NOSUPERUSER NOBYPASSRLS "
                        f"PASSWORD '{password}'"
                    )
                )
                conn.execute(text("GRANT USAGE, CREATE ON SCHEMA public TO sentinel_rls_owner"))
        finally:
            admin_engine.dispose()
        yield (
            make_url(admin_url)
            .set(username="sentinel_rls_owner", password=password)
            .render_as_string(hide_password=False)
        )


@pytest.fixture
async def rls_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """Migrate through head (RLS live from 0006), hand back an async engine, tear
    back to base so each test starts clean. The engine's role owns the tables
    (it ran the migrations) — which is exactly why FORCE RLS matters and why
    these tests connecting as it are a real owner-bypass check."""
    cfg = _alembic_config(postgres_url)
    command.upgrade(cfg, "head")
    engine = create_async_engine(postgres_url)
    try:
        yield engine
    finally:
        await engine.dispose()
        command.downgrade(cfg, "base")
