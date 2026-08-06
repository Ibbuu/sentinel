"""Integration tests for the outbox emit helper against real Postgres."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Event as EventRow
from sentinel.db.models import EventDelivery
from sentinel.events.catalog import EventType, build_event
from sentinel.events.envelope import Event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


class _FakeAdapter:
    async def on_event(self, event: Event) -> None:  # pragma: no cover - never called here
        return None


def _approval_event() -> Event:
    approval_id, incident_id = uuid4(), uuid4()
    return build_event(
        EventType.APPROVAL_REQUESTED,
        tenant_id=DEFAULT_TENANT_ID,
        correlation_id=uuid4(),
        aggregate_type="approval",
        aggregate_id=approval_id,
        payload={
            "approval_id": str(approval_id),
            "incident_id": str(incident_id),
            "risk_score": 0.4,
        },
    )


def _evidence_event() -> Event:
    return build_event(
        EventType.EVIDENCE_COLLECTED,
        tenant_id=DEFAULT_TENANT_ID,
        correlation_id=uuid4(),
        aggregate_type="evidence",
        aggregate_id=uuid4(),
        payload={
            "evidence_id": str(uuid4()),
            "incident_id": str(uuid4()),
            "source": "kubernetes",
            "tool_name": "get_pod_status",
        },
    )


async def _published_at(session: AsyncSession, event_id: UUID) -> object:
    # Column select reads DB truth (not an identity-mapped ORM attribute).
    return (
        await session.execute(select(EventRow.published_at).where(EventRow.event_id == event_id))
    ).scalar_one()


async def test_emit_inserts_a_row_for_the_interested_subscriber(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=_FakeAdapter())

    event = _approval_event()
    created = await emit(db_session, event, registry)
    await db_session.commit()

    assert created == ["slack"]
    deliveries = (
        (
            await db_session.execute(
                select(EventDelivery).where(EventDelivery.event_id == event.event_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(deliveries) == 1
    assert deliveries[0].subscriber == "slack"
    assert deliveries[0].status == "pending"
    assert deliveries[0].attempts == 0
    # Has an interested subscriber → not published until delivered.
    assert await _published_at(db_session, event.event_id) is None


async def test_emit_inserts_no_row_for_uninterested_subscriber(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=_FakeAdapter())

    event = _evidence_event()  # slack didn't subscribe to EvidenceCollected
    created = await emit(db_session, event, registry)
    await db_session.commit()

    assert created == []
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(EventDelivery)
            .where(EventDelivery.event_id == event.event_id)
        )
    ).scalar_one()
    assert count == 0
    # Nobody cared → fully published on emit.
    assert await _published_at(db_session, event.event_id) is not None
