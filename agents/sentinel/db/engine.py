"""Async SQLAlchemy engine + session factory (psycopg v3).

One driver, one ``DATABASE_URL``, one connection pool — shared between the
ORM here and the LangGraph checkpointer added in chunk 4. The URL must use
the psycopg dialect, e.g. ``postgresql+psycopg://user:pass@host/sentinel``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from sentinel.config import get_settings


def create_engine(database_url: str) -> AsyncEngine:
    """Build an async engine for the given URL.

    ``pool_pre_ping`` guards against stale connections after RDS failovers
    or idle timeouts — cheap insurance for a long-lived server process.
    """

    return create_async_engine(database_url, pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory. ``expire_on_commit=False`` so ORM objects stay usable
    after the transaction commits — the graph nodes read attributes off
    freshly-committed rows without triggering a lazy reload."""

    return async_sessionmaker(engine, expire_on_commit=False)


@lru_cache
def get_engine() -> AsyncEngine:
    """Process-wide async engine, built from settings and cached."""

    return create_engine(get_settings().database_url)


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Process-wide session factory, cached."""

    return create_session_factory(get_engine())


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional scope: commit on success, roll back on error, always
    close. Repository calls run inside one of these."""

    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
