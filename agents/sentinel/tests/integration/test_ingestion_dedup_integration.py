"""Dedup query + partial unique index against real Postgres (ADR 0007).

These exercise the two halves of the dedup design: the rolling-window lookup
(``find_active_incident_by_fingerprint``) and the ``ix_incidents_dedup_active``
partial unique index that guarantees at most one OPEN incident per fingerprint.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Event, Incident, ManualReport
from sentinel.db.repository import TenantScopedRepository, tenant_scoped
from sentinel.events.registry import SubscriberRegistry
from sentinel.ingesters.manual import ManualIngester
from sentinel.ingesters.service import IngestService
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def _open(repo: TenantScopedRepository, fingerprint: str) -> object:
    return await repo.add_incident(
        correlation_id=uuid4(),
        status="open",
        alert_source="alertmanager",
        alert_payload={},
        fingerprint=fingerprint,
    )


async def test_dedup_matches_open_and_recent_but_not_stale(db_session: AsyncSession) -> None:
    repo = TenantScopedRepository(db_session, DEFAULT_TENANT_ID)
    now = datetime.now(UTC)

    incident = await _open(repo, "A")
    await db_session.commit()

    # Open → deduped; a different fingerprint → not.
    found = await repo.find_active_incident_by_fingerprint("A")
    assert found is not None and found.id == incident.id
    assert await repo.find_active_incident_by_fingerprint("Z") is None

    # Closed but opened within the window → still deduped (flapping re-fire).
    incident.closed_at = now
    await db_session.commit()
    found = await repo.find_active_incident_by_fingerprint("A")
    assert found is not None and found.id == incident.id

    # Closed and opened more than an hour ago → stale, safe to open anew.
    incident.opened_at = now - timedelta(hours=2)
    await db_session.commit()
    assert await repo.find_active_incident_by_fingerprint("A") is None


async def test_partial_unique_index_blocks_a_second_open_incident(db_session: AsyncSession) -> None:
    repo = TenantScopedRepository(db_session, DEFAULT_TENANT_ID)

    await _open(repo, "DUP")
    await db_session.commit()

    # A second OPEN incident with the same (tenant, fingerprint) violates
    # ix_incidents_dedup_active — the race-safe backstop.
    with pytest.raises(IntegrityError):
        await _open(repo, "DUP")
    await db_session.rollback()

    # Once the first is closed, a new open incident for the same fingerprint
    # is allowed again (the index only covers closed_at IS NULL).
    first = await repo.find_active_incident_by_fingerprint("DUP")
    assert first is not None
    first.closed_at = datetime.now(UTC)
    await db_session.commit()
    reopened = await _open(repo, "DUP")
    await db_session.commit()
    assert reopened is not None


async def test_concurrent_ingestion_returns_one_incident(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    original_lookup = TenantScopedRepository.find_active_incident_by_fingerprint
    both_looked = asyncio.Event()
    lookups = 0

    async def synchronized_lookup(
        repo: TenantScopedRepository, fingerprint: str
    ) -> Incident | None:
        nonlocal lookups
        result = await original_lookup(repo, fingerprint)
        lookups += 1
        if lookups <= 2:
            if lookups == 2:
                both_looked.set()
            await asyncio.wait_for(both_looked.wait(), timeout=10)
        return result

    monkeypatch.setattr(
        TenantScopedRepository, "find_active_incident_by_fingerprint", synchronized_lookup
    )
    started = []

    async def start_run(incident_id, state):
        started.append(incident_id)

    service = IngestService(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        start_run=start_run,
    )
    trigger = ManualIngester().parse(
        {"description": "concurrent report", "severity": "sev2", "reported_by": "test"}
    )
    first, second = await asyncio.wait_for(
        asyncio.gather(service.ingest(trigger), service.ingest(trigger)), timeout=20
    )
    assert first.incident_id == second.incident_id
    assert sorted([first.deduped, second.deduped]) == [False, True]
    assert started == [first.incident_id]
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _repo):
        assert len((await session.execute(select(Incident))).scalars().all()) == 1
        assert len((await session.execute(select(ManualReport))).scalars().all()) == 1
        assert len((await session.execute(select(Event))).scalars().all()) == 2
