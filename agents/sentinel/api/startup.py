"""Interrupted-thread resume scan (design §8, ADR 0007).

On startup the API flags every undecided approval ``resumeable`` — a pending
approval is exactly a graph thread paused at the risk-node ``interrupt()``. It
does **not** auto-resume: a stale approval executing a remediation against a
cluster that has moved on is the failure this guards against. The operator
sees ``[resumeable]`` in ``sentinel approvals pending`` and decides.
Submitted but unclaimed decisions instead require admin review (ADR 0020).

``/readyz`` stays down until this has run (§7): the pod is live but not ready
until the scan completes.
"""

import logging
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.repository import tenant_scoped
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
    approval and no queued start. Those are failed so they don't hang at
    'open' forever. Unclaimed starts are dispatched separately (ADR 0019)."""
    async with tenant_scoped(session_factory, tenant_id) as (session, repo):
        await repo.write_gate()
        unknown = await repo.mark_interrupted_remediations_unknown()
        if unknown:
            await repo.pause_writes(actor="startup-reconcile", reason="interrupted remediation")
            if registry is not None:
                await emit(
                    session,
                    build_event(
                        EventType.WRITE_GATE_CHANGED,
                        tenant_id=tenant_id,
                        correlation_id=uuid4(),
                        aggregate_type="tenant",
                        aggregate_id=tenant_id,
                        payload={"paused": True, "reason": "interrupted remediation"},
                        actor="startup-reconcile",
                    ),
                    registry,
                )
        for remediation in unknown:
            incident = await repo.get_incident(remediation.incident_id)
            if incident is None:
                raise RuntimeError(f"incident missing for remediation {remediation.id}")
            if registry is not None:
                await emit(
                    session,
                    build_event(
                        EventType.REMEDIATION_EXECUTED,
                        tenant_id=tenant_id,
                        correlation_id=incident.correlation_id,
                        aggregate_type="remediation",
                        aggregate_id=remediation.id,
                        payload={
                            "remediation_id": str(remediation.id),
                            "incident_id": str(incident.id),
                            "action_type": remediation.action_type,
                            "status": "unknown",
                        },
                        actor="startup-reconcile",
                    ),
                    registry,
                )
            if incident.closed_at is None:
                if registry is not None:
                    await emit(
                        session,
                        build_event(
                            EventType.INCIDENT_CLOSED,
                            tenant_id=tenant_id,
                            correlation_id=incident.correlation_id,
                            aggregate_type="incident",
                            aggregate_id=incident.id,
                            payload={"incident_id": str(incident.id), "status": "escalated"},
                            actor="startup-reconcile",
                        ),
                        registry,
                    )
                await repo.close_incident(incident.id, status="escalated")
        await repo.require_approval_resume_review()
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
    if unknown:
        log.error(
            "startup.unknown_remediations",
            extra={"remediation_ids": [str(item.id) for item in unknown]},
        )
    if orphaned:
        log.warning("startup.failed_orphaned_incidents", extra={"count": len(orphaned)})
    return ids
