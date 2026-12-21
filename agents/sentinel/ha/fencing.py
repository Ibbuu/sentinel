"""Experimental transaction fencing; not integrated into the runtime."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import TenantScopedRepository, tenant_scoped
from sentinel.ha.token import LeadershipToken


class StaleLeadership(Exception):
    """The transaction's leadership epoch is absent or no longer current."""


class _FencedSession(Session):
    pass


class _FencedAsyncSession(AsyncSession):
    sync_session_class = _FencedSession


@event.listens_for(_FencedSession, "after_begin")
def _fence_session_transaction(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    token = session.info["leadership_token"]
    if not isinstance(token, LeadershipToken):
        raise RuntimeError("fenced session has no leadership token")
    connection.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(token.tenant_id)},
    )
    statement = (
        select(LeadershipEpoch.epoch)
        .where(LeadershipEpoch.tenant_id == token.tenant_id)
        .with_for_update(read=True)
    )
    if connection.execute(statement).scalar_one_or_none() != token.epoch:
        raise StaleLeadership("leadership epoch is no longer current")


def create_fenced_session_factory(
    engine: AsyncEngine, token: LeadershipToken
) -> async_sessionmaker[AsyncSession]:
    """Fence every transaction, including direct session use, before its first query."""
    return async_sessionmaker[AsyncSession](
        engine,
        class_=_FencedAsyncSession,
        expire_on_commit=False,
        info={"leadership_token": token},
    )


async def fence_transaction(session: AsyncSession, token: LeadershipToken) -> None:
    """Hold a shared epoch-row lock until the caller's transaction ends."""
    statement = (
        select(LeadershipEpoch.epoch)
        .where(LeadershipEpoch.tenant_id == token.tenant_id)
        .with_for_update(read=True)
    )
    epoch = (await session.execute(statement)).scalar_one_or_none()
    if epoch != token.epoch:
        raise StaleLeadership("leadership epoch is no longer current")


@asynccontextmanager
async def fenced_tenant_scoped(
    session_factory: async_sessionmaker[AsyncSession], token: LeadershipToken
) -> AsyncIterator[tuple[AsyncSession, TenantScopedRepository]]:
    async with tenant_scoped(session_factory, token.tenant_id) as (session, repo):
        await fence_transaction(session, token)
        yield session, repo
