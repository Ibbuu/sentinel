"""Durable checkpoint dispatch, isolated for testing and opt-in in runtime."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.collector import AuditCollectorClient, AuditCollectorError
from sentinel.audit.dispatch import dispatch_next_checkpoint
from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import AuditLedgerConflict, tenant_scoped
from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.token import LeadershipToken
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_audit_ledger import action
from sentinel.tests.unit.audit_collector_reference import ReferenceCollector

pytestmark = pytest.mark.integration
TOKEN = "a" * 32


async def setup_stream(factory: async_sessionmaker[AsyncSession]) -> LeadershipToken:
    async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        await repo.initialize_audit_stream(uuid4())
        await repo.append_audit_action(action())
        await repo.append_audit_action(action())
    return LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)


async def enrolled_collector(factory: async_sessionmaker[AsyncSession]) -> ReferenceCollector:
    async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (_, repo):
        checkpoint = await repo.next_audit_checkpoint()
        assert checkpoint is not None
    reference = ReferenceCollector(TOKEN, DEFAULT_TENANT_ID)
    reference.enroll(checkpoint.stream_id)
    return reference


async def test_lost_ack_retries_and_persists_ordered_progress(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    calls = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        response = await reference.handle(request)
        calls += 1
        if calls == 1:
            raise httpx.ReadError("ack lost")
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await dispatch_next_checkpoint(session_factory, token, client)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            assert (await repo.next_audit_checkpoint()).sequence == 1
        assert await dispatch_next_checkpoint(session_factory, token, client)
        assert await dispatch_next_checkpoint(session_factory, token, client)
        assert not await dispatch_next_checkpoint(session_factory, token, client)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.next_audit_checkpoint() is None
    records = next(iter(reference.records.values()))
    assert [record.sequence for record in records] == [1, 2]


async def test_stale_leader_cannot_persist_ack_after_send(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)

    async def transport(request: httpx.Request) -> httpx.Response:
        response = await reference.handle(request)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
            await session.execute(text("UPDATE leadership_epochs SET epoch = 2"))
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        with pytest.raises(StaleLeadership):
            await dispatch_next_checkpoint(session_factory, token, client)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            checkpoint = await repo.next_audit_checkpoint()
            assert checkpoint is not None and checkpoint.sequence == 1
        with pytest.raises(StaleLeadership):
            await dispatch_next_checkpoint(session_factory, token, client)
        assert await dispatch_next_checkpoint(
            session_factory, LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=2), client
        )


async def test_lag_boundary_uses_database_insert_time_and_blocks_at_limit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(
            text(
                "UPDATE audit_records SET recorded_at = clock_timestamp() - interval '61 seconds' WHERE sequence = 1"
            )
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="overdue"):
            await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
        with pytest.raises(ValueError):
            await repo.require_audit_checkpoint_fresh(timedelta(0))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        await session.execute(
            text(
                "UPDATE audit_records SET recorded_at = clock_timestamp() + interval '1 hour' WHERE sequence = 1"
            )
        )
        with pytest.raises(AuditLedgerConflict, match="future"):
            await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))


async def test_backlog_gate_missing_stream_empty_stream_and_recovery(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="not initialized"):
            await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
        await repo.initialize_audit_stream(uuid4())
        await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
        await repo.append_audit_action(action())
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        await session.execute(
            text("UPDATE audit_records SET recorded_at = clock_timestamp() - interval '61 seconds'")
        )
        with pytest.raises(AuditLedgerConflict, match="overdue"):
            await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
        checkpoint = await repo.next_audit_checkpoint()
        assert checkpoint is not None
        await repo.acknowledge_audit_checkpoint(checkpoint)
        await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))


async def test_acknowledgement_rejects_gaps_conflicts_and_corruption(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        records = await repo.list_audit_records()
        first, second = (record.checkpoint() for record in records)
        with pytest.raises(AuditLedgerConflict, match="next checkpoint"):
            await repo.acknowledge_audit_checkpoint(second)
        with pytest.raises(AuditLedgerConflict, match="next checkpoint"):
            await repo.acknowledge_audit_checkpoint(first.model_copy(update={"digest": "f" * 64}))
        with pytest.raises(AuditLedgerConflict, match="stream mismatch"):
            await repo.acknowledge_audit_checkpoint(first.model_copy(update={"tenant_id": uuid4()}))
        await repo.acknowledge_audit_checkpoint(first)
        await repo.acknowledge_audit_checkpoint(first)
        with pytest.raises(AuditLedgerConflict, match="conflicting duplicate"):
            await repo.acknowledge_audit_checkpoint(first.model_copy(update={"digest": "f" * 64}))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records WHERE sequence = 1"))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="acknowledgement"):
            await repo.next_audit_checkpoint()


async def test_acknowledgement_rollback_and_collector_state_loss(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            first = await repo.next_audit_checkpoint()
            assert first is not None
        await client.send(first)
        with pytest.raises(RuntimeError, match="rollback"):
            async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
                await repo.acknowledge_audit_checkpoint(first)
                raise RuntimeError("rollback")
        assert await dispatch_next_checkpoint(session_factory, token, client)
    empty_collector = await enrolled_collector(session_factory)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(empty_collector.handle),
    ) as client:
        with pytest.raises(AuditCollectorError, match="HTTP 409"):
            await dispatch_next_checkpoint(session_factory, token, client)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        second = await repo.next_audit_checkpoint()
        assert second is not None and second.sequence == 2


async def test_concurrent_dispatch_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    ready = asyncio.Event()
    requests = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=5)
        return await reference.handle(request)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        assert all(
            await asyncio.gather(
                dispatch_next_checkpoint(session_factory, token, client),
                dispatch_next_checkpoint(session_factory, token, client),
            )
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert (await repo.next_audit_checkpoint()).sequence == 2
