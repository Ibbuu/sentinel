"""Reconciliation compares a caller-supplied external head; it does not recover state."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.collector import AuditCheckpoint, AuditCollectorClient, AuditCollectorError
from sentinel.audit.dispatch import prepare_audit_startup, reconcile_collector_head
from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import AuditLedgerConflict, tenant_scoped
from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.token import LeadershipToken
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_audit_ledger import action
from sentinel.tests.unit.audit_collector_reference import ReferenceCollector

pytestmark = pytest.mark.integration


async def setup_stream(
    factory: async_sessionmaker[AsyncSession],
) -> list[AuditCheckpoint]:
    async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())
        first = await repo.append_audit_action(action())
        second = await repo.append_audit_action(action())
        return [first.checkpoint(), second.checkpoint()]


async def test_external_head_reports_unanchored_tail_and_ack_progress(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        report = await repo.reconcile_audit_checkpoint(first)
        assert report.records == 2
        assert report.external_sequence == 1
        assert report.local_acknowledged_sequence == 0
        assert report.unanchored_records == 1
        await repo.acknowledge_audit_checkpoint(first)
        report = await repo.reconcile_audit_checkpoint(second)
        assert report.external_sequence == 2
        assert report.local_acknowledged_sequence == 1
        assert report.unanchored_records == 0
        # Reconciliation never updates the locally acknowledged checkpoint.
        assert await repo.next_audit_checkpoint() == second


async def test_missing_stale_or_mismatched_external_head_fails(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="external checkpoint is required"):
            await repo.reconcile_audit_checkpoint(None)
        for invalid in (
            first.model_copy(update={"tenant_id": uuid4()}),
            first.model_copy(update={"stream_id": uuid4()}),
            first.model_copy(update={"digest": "f" * 64}),
            first.model_copy(update={"sequence": 3}),
            first.model_copy(update={"sequence": 0}),
        ):
            with pytest.raises(AuditLedgerConflict, match="external checkpoint"):
                await repo.reconcile_audit_checkpoint(invalid)
        await repo.acknowledge_audit_checkpoint(first)
        await repo.acknowledge_audit_checkpoint(second)
        with pytest.raises(AuditLedgerConflict, match="behind local acknowledgement"):
            await repo.reconcile_audit_checkpoint(first)


async def test_missing_stream_and_restored_truncated_database_fail(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records WHERE sequence = 2"))
        await session.execute(
            text("UPDATE audit_streams SET head_sequence = 1, head_digest = :digest"),
            {"digest": first.digest},
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="external checkpoint"):
            await repo.reconcile_audit_checkpoint(second)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records"))
        await session.execute(text("DELETE FROM audit_streams"))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="not initialized"):
            await repo.reconcile_audit_checkpoint(first)


async def test_reconciliation_snapshot_serializes_with_append(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _ = await setup_stream(session_factory)

    async def append() -> None:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
            await session.execute(text("SET LOCAL lock_timeout = '250ms'"))
            await repo.append_audit_action(action())

    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        report = await repo.reconcile_audit_checkpoint(first)
        with pytest.raises(DBAPIError, match="lock timeout"):
            await asyncio.wait_for(append(), 5)
        assert report.records == 2
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.append_audit_action(action())
        assert (await repo.reconcile_audit_checkpoint(first)).records == 3


async def test_corrupted_local_history_or_acknowledgement_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.acknowledge_audit_checkpoint(first)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(
            text("UPDATE audit_streams SET acknowledged_digest = :digest"),
            {"digest": "f" * 64},
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="acknowledgement"):
            await repo.reconcile_audit_checkpoint(second)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(
            text("UPDATE audit_streams SET acknowledged_digest = :digest"),
            {"digest": first.digest},
        )
        await session.execute(
            text("UPDATE audit_records SET canonical_bytes = :body WHERE sequence = 1"),
            {"body": b"{}"},
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="persisted audit record"):
            await repo.reconcile_audit_checkpoint(second)


async def test_fenced_collector_head_reconciliation_does_not_mutate_progress(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    secret = "a" * 32
    reference = ReferenceCollector(secret, DEFAULT_TENANT_ID)
    reference.enroll(first.stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(secret),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditLedgerConflict, match="collector is empty"):
            await reconcile_collector_head(session_factory, token, first.stream_id, client)
        await client.send(first)
        report = await reconcile_collector_head(session_factory, token, first.stream_id, client)
        assert report.external_sequence == 1
        assert report.local_acknowledged_sequence == 0
        assert report.unanchored_records == 1
        await client.send(second)
        with pytest.raises(StaleLeadership):
            await reconcile_collector_head(
                session_factory,
                LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=2),
                first.stream_id,
                client,
            )
        with pytest.raises(AuditCollectorError, match="identity"):
            await reconcile_collector_head(session_factory, token, uuid4(), client)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.next_audit_checkpoint() == first


async def test_empty_preenrolled_stream_requires_matching_empty_local_stream(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id = uuid4()
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    reference = ReferenceCollector("a" * 32, DEFAULT_TENANT_ID)
    reference.enroll(stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("a" * 32),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
            session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        with pytest.raises(AuditLedgerConflict, match="not initialized"):
            await reconcile_collector_head(session_factory, token, stream_id, client)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.initialize_audit_stream(uuid4())
        with pytest.raises(AuditLedgerConflict, match="stream identity"):
            await reconcile_collector_head(session_factory, token, stream_id, client)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
            await session.execute(text("DELETE FROM audit_streams"))
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.initialize_audit_stream(stream_id)
        report = await reconcile_collector_head(session_factory, token, stream_id, client)
        assert report.records == report.external_sequence == report.local_acknowledged_sequence == 0
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.append_audit_action(action())
        with pytest.raises(AuditLedgerConflict, match="collector is empty"):
            await reconcile_collector_head(session_factory, token, stream_id, client)


async def test_audit_startup_initializes_only_empty_pre_enrolled_stream(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id = uuid4()
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))

    empty_reference = ReferenceCollector("a" * 32, DEFAULT_TENANT_ID)
    empty_reference.enroll(stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("a" * 32),
        transport=httpx.MockTransport(empty_reference.handle),
    ) as client:
        report = await prepare_audit_startup(session_factory, token, stream_id, client)
        assert report.records == report.external_sequence == 0
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            assert await repo.list_audit_records() == []

    nonempty_reference = ReferenceCollector("b" * 32, DEFAULT_TENANT_ID)
    nonempty_reference.enroll(stream_id)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records"))
        await session.execute(text("DELETE FROM audit_streams"))
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("b" * 32),
        transport=httpx.MockTransport(nonempty_reference.handle),
    ) as client:
        checkpoint = AuditCheckpoint(
            version=1,
            tenant_id=DEFAULT_TENANT_ID,
            stream_id=stream_id,
            sequence=1,
            digest="1" * 64,
            previous_digest="0" * 64,
        )
        await client.send(checkpoint)
        with pytest.raises(AuditLedgerConflict, match="not initialized"):
            await prepare_audit_startup(session_factory, token, stream_id, client)


async def test_audit_startup_blocks_overdue_uncheckpointed_tail(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = await setup_stream(session_factory)
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        await repo.acknowledge_audit_checkpoint(first)
        await session.execute(
            text(
                "UPDATE audit_records SET recorded_at = clock_timestamp() - interval '61 seconds' "
                "WHERE sequence = 2"
            )
        )
    reference = ReferenceCollector("a" * 32, DEFAULT_TENANT_ID)
    reference.enroll(first.stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("a" * 32),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        await client.send(first)
        await client.send(second)
        with pytest.raises(AuditLedgerConflict, match="overdue"):
            await prepare_audit_startup(session_factory, token, first.stream_id, client)


async def test_audit_startup_rejects_stream_mismatch(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id, wrong_stream = uuid4(), uuid4()
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        await repo.initialize_audit_stream(wrong_stream)
    reference = ReferenceCollector("a" * 32, DEFAULT_TENANT_ID)
    reference.enroll(stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("a" * 32),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditLedgerConflict, match="different stream"):
            await prepare_audit_startup(session_factory, token, stream_id, client)


async def test_collector_read_does_not_hold_lock_and_old_epoch_cannot_reconcile(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, _ = await setup_stream(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    reference = ReferenceCollector("a" * 32, DEFAULT_TENANT_ID)
    reference.enroll(first.stream_id)

    async def transport(request: httpx.Request) -> httpx.Response:
        response = await reference.handle(request)
        if request.method == "GET":
            async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
                await session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                await session.execute(text("UPDATE leadership_epochs SET epoch = 2"))
                await session.execute(text("SELECT * FROM audit_streams FOR UPDATE"))
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("a" * 32),
        transport=httpx.MockTransport(transport),
    ) as client:
        await client.send(first)
        with pytest.raises(StaleLeadership):
            await reconcile_collector_head(
                session_factory,
                LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
                first.stream_id,
                client,
            )
