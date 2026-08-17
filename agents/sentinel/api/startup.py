"""Interrupted-thread resume scan (design §8, ADR 0007).

On startup the API flags every undecided approval ``resumeable`` — a pending
approval is exactly a graph thread paused at the risk-node ``interrupt()``. It
does **not** auto-resume: a stale approval executing a remediation against a
cluster that has moved on is the failure this guards against. The operator
sees ``[resumeable]`` in ``sentinel approvals pending`` and decides.

``/readyz`` stays down until this has run (§7): the pod is live but not ready
until the scan completes.
"""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry

log = logging.getLogger(__name__)


async def resume_scan(
    session_factory: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
    registry: SubscriberRegistry | None = None,
) -> list[UUID]:
    """Mark pending approvals resumeable (logged, never auto-resumed), and
    reconcile orphaned incidents — ones left non-terminal with no pending
    approval, i.e. graph runs whose process died mid-flight. Those are failed so
    they don't hang at 'open' forever (a real gap found in resilience testing)."""
    async with session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, tenant_id)
        pending = await repo.mark_pending_approvals_resumeable()
        ids = [approval.id for approval in pending]
        orphaned = await repo.find_orphaned_incidents()
        for incident in orphaned:
            if registry is not None:
                await emit(
                    session,
                    build_event(
                        EventType.INCIDENT_CLOSED,
                        tenant_id=tenant_id,
                        correlation_id=incident.correlation_id,
                        aggregate_type="incident",
                        aggregate_id=incident.id,
                        payload={"incident_id": str(incident.id), "status": "failed"},
                        actor="startup-reconcile",
                    ),
                    registry,
                )
            await repo.close_incident(incident.id, status="failed")
    if ids:
        log.warning("startup.resumeable_approvals", extra={"count": len(ids)})
    if orphaned:
        log.warning("startup.failed_orphaned_incidents", extra={"count": len(orphaned)})
    return ids
