"""Postgres transaction fencing, without enabling multi-replica execution."""

import asyncio
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from sentinel.db.models import Event
from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType
from sentinel.events.registry import SubscriberRegistry
from sentinel.ha.activation import pause_for_acquisition
from sentinel.ha.fencing import StaleLeadership, create_fenced_session_factory, fenced_tenant_scoped
from sentinel.ha.leadership import PostgresLeadership
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.leadership_helpers import acquire_after_loss

pytestmark = pytest.mark.integration


async def test_successor_rejects_stale_unpause(
    postgres_url: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as old:
        assert await old.try_acquire()
        token = await old.advance_epoch()
        async with await psycopg.AsyncConnection.connect(
            postgres_url.replace("+psycopg", ""), autocommit=True
        ) as admin:
            await admin.execute("SELECT pg_terminate_backend(%s)", (old.backend_pid,))
        async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as successor:
            await acquire_after_loss(successor)
            next_token = await successor.advance_epoch()
            assert next_token.epoch > token.epoch
            async with fenced_tenant_scoped(session_factory, next_token) as (_, repo):
                await repo.pause_writes(actor="successor", reason="takeover")
            with pytest.raises(StaleLeadership):
                async with fenced_tenant_scoped(session_factory, token) as (_, repo):
                    await repo.unpause_writes(actor="stale", reason="stale transaction")
            async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
                gate = await repo.read_write_gate()
                assert gate is not None and gate.paused and gate.changed_by == "successor"


async def test_successor_waits_for_inflight_fenced_transaction(
    postgres_url: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as old:
        assert await old.try_acquire()
        token = await old.advance_epoch()
        async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as successor:
            async with fenced_tenant_scoped(session_factory, token) as (_, repo):
                await repo.pause_writes(actor="old", reason="in flight")
                async with await psycopg.AsyncConnection.connect(
                    postgres_url.replace("+psycopg", ""), autocommit=True
                ) as admin:
                    await admin.execute("SELECT pg_terminate_backend(%s)", (old.backend_pid,))
                await acquire_after_loss(successor)
                advance = asyncio.create_task(successor.advance_epoch())
                async with await psycopg.AsyncConnection.connect(
                    postgres_url.replace("+psycopg", ""), autocommit=True
                ) as admin:

                    async def wait_for_lock() -> None:
                        while True:
                            cursor = await admin.execute(
                                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                                (successor.backend_pid,),
                            )
                            row = await cursor.fetchone()
                            if row is not None and row[0] == "Lock":
                                return
                            if advance.done():
                                raise AssertionError("epoch advanced while transaction was open")
                            await asyncio.sleep(0.02)

                    await asyncio.wait_for(wait_for_lock(), 10)
            next_token = await asyncio.wait_for(advance, 10)
            assert next_token.epoch > token.epoch


async def test_epoch_advance_requires_advisory_lock(postgres_url: str) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as leadership:
        with pytest.raises(RuntimeError, match="leadership is not acquired"):
            await leadership.advance_epoch()


async def test_fenced_transactions_can_run_concurrently(
    postgres_url: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as leader:
        assert await leader.try_acquire()
        token = await leader.advance_epoch()
        async with (
            fenced_tenant_scoped(session_factory, token),
            fenced_tenant_scoped(session_factory, token),
        ):
            pass


async def test_fenced_factory_guards_repository_and_direct_sessions(
    postgres_url: str, migrated_async_engine: AsyncEngine
) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as old:
        assert await old.try_acquire()
        token = await old.advance_epoch()
        factory = create_fenced_session_factory(migrated_async_engine, token)
        async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.pause_writes(actor="old", reason="before failover")
        async with factory() as session, session.begin():
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
        with pytest.raises(RuntimeError, match="does not match"):
            async with tenant_scoped(factory, uuid4()):
                pass
        async with await psycopg.AsyncConnection.connect(
            postgres_url.replace("+psycopg", ""), autocommit=True
        ) as admin:
            await admin.execute("SELECT pg_terminate_backend(%s)", (old.backend_pid,))
        async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as successor:
            await acquire_after_loss(successor)
            await successor.advance_epoch()
            with pytest.raises(StaleLeadership):
                async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (_, repo):
                    await repo.unpause_writes(actor="old", reason="after failover")
            with pytest.raises(StaleLeadership):
                async with factory() as session, session.begin():
                    await session.execute(text("SELECT 1"))


async def test_acquisition_pauses_and_audits_in_one_transaction(
    postgres_url: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.unpause_writes(actor="admin", reason="test setup")
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as leader:
        assert await leader.try_acquire()
        token = await leader.advance_epoch()
        await pause_for_acquisition(session_factory, token, SubscriberRegistry())
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
            gate = await repo.read_write_gate()
            assert gate is not None and gate.paused and gate.changed_by == "leadership"
            events = (
                (
                    await session.execute(
                        select(Event).where(Event.event_type == EventType.WRITE_GATE_CHANGED.value)
                    )
                )
                .scalars()
                .all()
            )
            assert len(events) == 1
            assert events[0].event_metadata["actor"] == "leadership"


async def test_acquisition_pause_rolls_back_if_audit_fails(
    postgres_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.unpause_writes(actor="admin", reason="test setup")
    registry = SubscriberRegistry()

    def fail(_event_type: str) -> None:
        raise RuntimeError("audit failure")

    monkeypatch.setattr(registry, "matching", fail)
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as leader:
        assert await leader.try_acquire()
        token = await leader.advance_epoch()
        with pytest.raises(RuntimeError, match="audit failure"):
            await pause_for_acquisition(session_factory, token, registry)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        gate = await repo.read_write_gate()
        assert gate is not None and not gate.paused
