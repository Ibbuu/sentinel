"""Integration tests for the tenant-scoped repository against real Postgres."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sentinel.db.repository import TenantScopedRepository
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def test_incident_and_children_roundtrip(migrated_async_engine: AsyncEngine) -> None:
    async with AsyncSession(migrated_async_engine) as session:
        repo = TenantScopedRepository(session, DEFAULT_TENANT_ID)

        incident = await repo.add_incident(
            correlation_id=uuid4(),
            status="open",
            alert_source="manual",
            alert_payload={"summary": "cartservice down"},
        )
        plan = await repo.add_plan(incident_id=incident.id, steps={"steps": ["describe pod"]})
        evidence = await repo.add_evidence(
            incident_id=incident.id,
            source="kubernetes",
            tool_name="get_pod_status",
            payload={"phase": "CrashLoopBackOff"},
        )
        await session.commit()

        fetched = await repo.get_incident(incident.id)
        assert fetched is not None
        assert fetched.status == "open"
        assert fetched.alert_payload == {"summary": "cartservice down"}

        plans = await repo.list_plans(incident.id)
        assert [p.id for p in plans] == [plan.id]

        evidence_rows = await repo.list_evidence(incident.id)
        assert [e.id for e in evidence_rows] == [evidence.id]


async def test_reads_are_tenant_scoped(migrated_async_engine: AsyncEngine) -> None:
    """A repository for a different tenant cannot see this tenant's rows —
    the ORM-layer enforcement of ADR 0004 §1."""
    async with AsyncSession(migrated_async_engine) as session:
        owner = TenantScopedRepository(session, DEFAULT_TENANT_ID)
        incident = await owner.add_incident(
            correlation_id=uuid4(),
            status="open",
            alert_source="alertmanager",
            alert_payload={},
        )
        await session.commit()

        other_tenant = TenantScopedRepository(session, uuid4())
        assert await other_tenant.get_incident(incident.id) is None
        assert list(await other_tenant.list_incidents()) == []

        # The owner still sees it.
        assert await owner.get_incident(incident.id) is not None
        assert len(await owner.list_incidents(status="open")) == 1
