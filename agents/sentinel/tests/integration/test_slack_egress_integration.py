"""Slack egress through the real relay + delivery rows (ADR 0007 request).

Proves the point of chunk 2's per-subscriber delivery tracking: when Slack
500s, only *its* delivery row takes the attempts++/backoff hit; a co-registered
subscriber on the same event is delivered untouched.
"""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Event as EventRow
from sentinel.db.models import EventDelivery
from sentinel.egress.slack import EVENT_TYPES, SUBSCRIBER_NAME, SlackEgressAdapter
from sentinel.events.catalog import EventType, build_event
from sentinel.events.envelope import Event, utcnow
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.events.relay import relay_once
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


class _Recorder:
    def __init__(self) -> None:
        self.received: list[UUID] = []

    async def on_event(self, event: Event) -> None:
        self.received.append(event.event_id)


async def _failing_transport(url: str, body: dict[str, object]) -> int:
    return 500


async def _delivery(session: AsyncSession, event_id: UUID, subscriber: str) -> EventDelivery:
    return (
        await session.execute(
            select(EventDelivery).where(
                EventDelivery.event_id == event_id, EventDelivery.subscriber == subscriber
            )
        )
    ).scalar_one()


async def test_slack_500_marks_only_its_own_delivery_row(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    slack = SlackEgressAdapter("https://hooks.slack.test/x", transport=_failing_transport)
    other = _Recorder()
    registry.register(SUBSCRIBER_NAME, event_types=EVENT_TYPES, handler=slack)
    registry.register("memory", event_types={EventType.APPROVAL_REQUESTED.value}, handler=other)

    approval_id, incident_id = uuid4(), uuid4()
    event = build_event(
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
    await emit(db_session, event, registry)
    await db_session.commit()

    now = utcnow()
    await relay_once(db_session, registry, now=now)
    await db_session.commit()

    # Slack's row took the failure: one attempt, still pending, backed off.
    slack_row = await _delivery(db_session, event.event_id, SUBSCRIBER_NAME)
    assert slack_row.status == "pending"
    assert slack_row.attempts == 1
    assert slack_row.next_attempt_at > now
    assert slack_row.last_error is not None and "500" in slack_row.last_error

    # The co-registered subscriber was delivered, untouched by Slack's failure.
    memory_row = await _delivery(db_session, event.event_id, "memory")
    assert memory_row.status == "delivered"
    assert other.received == [event.event_id]

    # Not every delivery succeeded → the event is not marked published.
    published_at = (
        await db_session.execute(
            select(EventRow.published_at).where(EventRow.event_id == event.event_id)
        )
    ).scalar_one()
    assert published_at is None
