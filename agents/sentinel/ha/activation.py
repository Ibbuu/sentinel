"""Preparation steps for a future leader lifecycle; not wired into runtime."""

from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.ha.fencing import fenced_tenant_scoped
from sentinel.ha.token import LeadershipToken


async def pause_for_acquisition(
    session_factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    registry: SubscriberRegistry,
) -> None:
    """Pause and audit before permitting a newly acquired leader to run."""
    async with fenced_tenant_scoped(session_factory, token) as (session, repo):
        await repo.pause_writes(actor="leadership", reason="leadership acquired")
        await emit(
            session,
            build_event(
                EventType.WRITE_GATE_CHANGED,
                tenant_id=token.tenant_id,
                correlation_id=uuid4(),
                aggregate_type="tenant",
                aggregate_id=token.tenant_id,
                payload={"paused": True, "reason": "leadership acquired"},
                actor="leadership",
            ),
            registry,
        )
