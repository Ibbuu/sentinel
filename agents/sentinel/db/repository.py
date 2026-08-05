"""Tenant-scoped repository — the only place queries are built (design §2).

Every method is scoped by the ``tenant_id`` the repository was constructed
with. In Phase 1 that scoping is a discipline enforced here in the ORM
layer; a future phase adds Postgres row-level security so it is enforced by
the database too (ADR 0004 §1). Because of that, *no query anywhere else in
the codebase touches these tables directly* — they go through this class.

Chunk 1 implements the incident aggregate plus two children (plans,
evidence) to establish the pattern and prove tenant scoping. The remaining
aggregates get their repository methods in the chunks that first need them.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Evidence, Incident, Plan


class TenantScopedRepository:
    """Data access for exactly one tenant.

    Construct it with the tenant id (in Phase 1, always
    ``settings.default_tenant_id``); every read filters on it and every
    write stamps it, so a caller cannot accidentally reach across tenants.
    """

    def __init__(self, session: AsyncSession, tenant_id: UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    # --- incidents ---------------------------------------------------------

    async def add_incident(
        self,
        *,
        correlation_id: UUID,
        status: str,
        alert_source: str,
        alert_payload: dict[str, object],
        reported_by: str | None = None,
    ) -> Incident:
        """Insert an incident for this tenant and return the persisted row."""

        incident = Incident(
            tenant_id=self._tenant_id,
            correlation_id=correlation_id,
            status=status,
            alert_source=alert_source,
            alert_payload=dict(alert_payload),
            reported_by=reported_by,
        )
        self._session.add(incident)
        await self._session.flush()
        return incident

    async def get_incident(self, incident_id: UUID) -> Incident | None:
        """Fetch one incident by id, scoped to this tenant. Returns ``None``
        if it does not exist *or* belongs to another tenant."""

        stmt = select(Incident).where(
            Incident.tenant_id == self._tenant_id,
            Incident.id == incident_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_incidents(self, *, status: str | None = None) -> Sequence[Incident]:
        """List this tenant's incidents, newest first, optionally by status."""

        stmt = select(Incident).where(Incident.tenant_id == self._tenant_id)
        if status is not None:
            stmt = stmt.where(Incident.status == status)
        stmt = stmt.order_by(Incident.opened_at.desc())
        return (await self._session.execute(stmt)).scalars().all()

    # --- plans -------------------------------------------------------------

    async def add_plan(self, *, incident_id: UUID, steps: dict[str, object]) -> Plan:
        """Insert a plan row for an incident owned by this tenant."""

        plan = Plan(tenant_id=self._tenant_id, incident_id=incident_id, steps=dict(steps))
        self._session.add(plan)
        await self._session.flush()
        return plan

    async def list_plans(self, incident_id: UUID) -> Sequence[Plan]:
        stmt = (
            select(Plan)
            .where(Plan.tenant_id == self._tenant_id, Plan.incident_id == incident_id)
            .order_by(Plan.created_at.asc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    # --- evidence ----------------------------------------------------------

    async def add_evidence(
        self,
        *,
        incident_id: UUID,
        source: str,
        tool_name: str,
        payload: dict[str, object],
    ) -> Evidence:
        """Insert one evidence row (one per MCP tool call, in Phase 1)."""

        evidence = Evidence(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            source=source,
            tool_name=tool_name,
            payload=dict(payload),
        )
        self._session.add(evidence)
        await self._session.flush()
        return evidence

    async def list_evidence(self, incident_id: UUID) -> Sequence[Evidence]:
        stmt = (
            select(Evidence)
            .where(Evidence.tenant_id == self._tenant_id, Evidence.incident_id == incident_id)
            .order_by(Evidence.collected_at.asc())
        )
        return (await self._session.execute(stmt)).scalars().all()
