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

log = logging.getLogger(__name__)


async def resume_scan(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: UUID
) -> list[UUID]:
    """Mark pending approvals resumeable; return their ids. Logged, never resumed."""
    async with session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, tenant_id)
        pending = await repo.mark_pending_approvals_resumeable()
        ids = [approval.id for approval in pending]
    if ids:
        log.warning("startup.resumeable_approvals", extra={"count": len(ids)})
    return ids
