"""Dedup query + partial unique index against real Postgres (ADR 0007).

These exercise the two halves of the dedup design: the rolling-window lookup
(``find_active_incident_by_fingerprint``) and the ``ix_incidents_dedup_active``
partial unique index that guarantees at most one OPEN incident per fingerprint.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.repository import TenantScopedRepository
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
