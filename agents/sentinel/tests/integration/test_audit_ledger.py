"""Postgres audit ledger foundation and transactional operational audit coverage."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.record import AuditAction, verify_records
from sentinel.db.repository import AuditLedgerConflict, tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


def action() -> AuditAction:
    return AuditAction(
        event_id=uuid4(),
        action="approval.decision_submitted",
        actor="operator",
        resource_type="approval",
        resource_id=uuid4(),
        outcome="approved",
        occurred_at=datetime.now(UTC),
    )


async def test_append_retry_conflict_and_rollback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id, first_action = uuid4(), action()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="not initialized"):
            await repo.append_audit_action(first_action)
        await repo.initialize_audit_stream(stream_id)
        first = await repo.append_audit_action(first_action)
        assert await repo.append_audit_action(first_action) == first
        with pytest.raises(AuditLedgerConflict, match="conflicting"):
            await repo.append_audit_action(first_action.model_copy(update={"actor": "different"}))
    with pytest.raises(RuntimeError, match="rollback"):
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.append_audit_action(action())
            raise RuntimeError("rollback")
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(stream_id)
        with pytest.raises(AuditLedgerConflict, match="different stream"):
            await repo.initialize_audit_stream(uuid4())
        second = await repo.append_audit_action(action())
        rows = await repo.list_audit_records()
        assert rows == [first, second]
        assert verify_records(rows, first.checkpoint()).unanchored_records == 1
        assert second.sequence == 2


async def test_concurrent_append_is_contiguous_and_serialized(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())

    async def append() -> None:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.append_audit_action(action())

    await asyncio.gather(*(append() for _ in range(12)))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        rows = await repo.list_audit_records()
    assert len(rows) == 12
    assert verify_records(rows).records == 12


async def test_concurrent_retries_record_one_action(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())
    item = action()

    async def append():
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            return await repo.append_audit_action(item)

    results = await asyncio.gather(*(append() for _ in range(8)))
    assert all(record == results[0] for record in results)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.list_audit_records() == [results[0]]


async def test_corrupted_head_is_not_extended(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())
        await repo.append_audit_action(action())
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(
            text("UPDATE audit_streams SET head_digest = :digest"), {"digest": "f" * 64}
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="head"):
            await repo.append_audit_action(action())


async def test_audit_and_domain_mutation_share_transaction(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())
    with pytest.raises(RuntimeError, match="failed audit"):
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            incident = await repo.add_incident(
                correlation_id=uuid4(), status="open", alert_source="manual", alert_payload={}
            )
            incident_id = incident.id
            await repo.append_audit_action(action())
            raise RuntimeError("failed audit")
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.get_incident(incident_id) is None
        assert await repo.list_audit_records() == []


async def test_missing_or_changed_record_is_rejected_when_reading(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(uuid4())
        await repo.append_audit_action(action())
        await repo.append_audit_action(action())
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records WHERE sequence = 1"))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="invalid audit stream"):
            await repo.list_audit_records()


async def test_operational_event_and_audit_record_commit_or_roll_back_together(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id = uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(stream_id)
    event = build_event(
        EventType.WRITE_GATE_CHANGED,
        tenant_id=DEFAULT_TENANT_ID,
        correlation_id=uuid4(),
        aggregate_type="tenant",
        aggregate_id=DEFAULT_TENANT_ID,
        payload={"paused": True, "reason": "audit test"},
        actor="admin",
    )
    with pytest.raises(RuntimeError, match="rollback audit"):
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
            await repo.pause_writes(actor="admin", reason="audit test")
            await emit(session, event, SubscriberRegistry())
            raise RuntimeError("rollback audit")
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        gate = await repo.read_write_gate()
        assert gate is not None and gate.paused is False
        assert await repo.list_audit_records() == []
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        await repo.pause_writes(actor="admin", reason="audit test")
        await emit(session, event, SubscriberRegistry())
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        gate = await repo.read_write_gate()
        records = await repo.list_audit_records()
        assert gate is not None and gate.paused is True
        assert len(records) == 1
        assert records[0].action.actor == "admin"
        assert records[0].action.resource_id == DEFAULT_TENANT_ID


async def test_uncheckpointed_count_tracks_acknowledgement(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id = uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(stream_id)
        assert await repo.audit_uncheckpointed_count() == 0
        first = await repo.append_audit_action(action())
        await repo.append_audit_action(action())
        assert await repo.audit_uncheckpointed_count() == 2
        await repo.acknowledge_audit_checkpoint(first.checkpoint())
        assert await repo.audit_uncheckpointed_count() == 1


async def test_audit_retention_and_archive_metadata(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    stream_id = uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.initialize_audit_stream(stream_id)
        first = await repo.append_audit_action(action())
        retention = await repo.configure_audit_retention(
            retention_days=365,
            archive_uri="s3://customer-audit/archives/",
            changed_by="admin",
        )
        assert retention.retention_days == 365
        with pytest.raises(AuditLedgerConflict, match="30"):
            await repo.configure_audit_retention(
                retention_days=29,
                archive_uri=None,
                changed_by="admin",
            )
        with pytest.raises(AuditLedgerConflict, match="externally acknowledged"):
            await repo.record_audit_archive(
                stream_id=stream_id,
                from_sequence=1,
                to_sequence=1,
                archive_uri="s3://customer-audit/archive.jsonl",
                sha256="1" * 64,
                external_checkpoint_digest=first.digest(),
                created_by="admin",
            )
        await repo.acknowledge_audit_checkpoint(first.checkpoint())
        archive = await repo.record_audit_archive(
            stream_id=stream_id,
            from_sequence=1,
            to_sequence=1,
            archive_uri="s3://customer-audit/archive.jsonl",
            sha256="1" * 64,
            external_checkpoint_digest=first.digest(),
            created_by="admin",
        )
        assert archive.to_sequence == 1
