"""Integration tests for the outbox relay against real Postgres."""

import random
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Event as EventRow
from sentinel.db.models import EventDelivery
from sentinel.events.catalog import EventType, build_event
from sentinel.events.envelope import Event, utcnow
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.events.relay import RelayStats, relay_once
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration

_SEED = random.Random(0)


class _Recorder:
    def __init__(self) -> None:
        self.received: list[UUID] = []

    async def on_event(self, event: Event) -> None:
        self.received.append(event.event_id)


class _Failing:
    def __init__(self) -> None:
        self.calls = 0

    async def on_event(self, event: Event) -> None:
        self.calls += 1
        raise RuntimeError("subscriber boom")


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


async def _delivery(session: AsyncSession, event_id: UUID, subscriber: str) -> EventDelivery:
    return (
        await session.execute(
            select(EventDelivery).where(
                EventDelivery.event_id == event_id, EventDelivery.subscriber == subscriber
            )
        )
    ).scalar_one()


async def _published_at(session: AsyncSession, event_id: UUID) -> object:
    return (
        await session.execute(select(EventRow.published_at).where(EventRow.event_id == event_id))
    ).scalar_one()


async def test_relay_delivers_pending_and_marks_published(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    recorder = _Recorder()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=recorder)
    event = _approval_event()
    await emit(db_session, event, registry)
    await db_session.commit()

    stats = await relay_once(db_session, registry, now=utcnow(), rng=_SEED)
    await db_session.commit()

    assert stats == RelayStats(delivered=1)
    assert recorder.received == [event.event_id]
    delivery = await _delivery(db_session, event.event_id, "slack")
    assert delivery.status == "delivered"
    assert delivery.delivered_at is not None
    assert await _published_at(db_session, event.event_id) is not None


async def test_failed_delivery_retries_and_is_not_repolled_early(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    failing = _Failing()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=failing)
    event = _approval_event()
    await emit(db_session, event, registry)
    await db_session.commit()

    now = utcnow()
    stats = await relay_once(db_session, registry, now=now, rng=_SEED)
    await db_session.commit()

    assert stats == RelayStats(retried=1)
    delivery = await _delivery(db_session, event.event_id, "slack")
    assert delivery.status == "pending"
    assert delivery.attempts == 1
    assert delivery.next_attempt_at > now
    assert delivery.last_error is not None
    assert await _published_at(db_session, event.event_id) is None

    # Same instant: the row's next_attempt_at is in the future → not repolled.
    stats2 = await relay_once(db_session, registry, now=now, rng=_SEED)
    await db_session.commit()
    assert stats2 == RelayStats()
    assert failing.calls == 1


async def test_dead_letter_after_threshold(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    failing = _Failing()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=failing)
    event = _approval_event()
    await emit(db_session, event, registry)
    await db_session.commit()

    # Nudge to the brink: one more failure (→ attempts 10) dead-letters it.
    delivery = await _delivery(db_session, event.event_id, "slack")
    delivery.attempts = 9
    delivery.next_attempt_at = utcnow() - timedelta(seconds=1)
    await db_session.commit()

    stats = await relay_once(db_session, registry, now=utcnow(), rng=_SEED)
    await db_session.commit()
    assert stats == RelayStats(dead_lettered=1)

    delivery = await _delivery(db_session, event.event_id, "slack")
    assert delivery.status == "dead_lettered"
    assert delivery.attempts == 10
    assert delivery.dead_lettered_at is not None

    # Terminal: excluded from future polls.
    stats2 = await relay_once(db_session, registry, now=utcnow(), rng=_SEED)
    assert stats2 == RelayStats()
    assert failing.calls == 1


async def test_published_at_requires_every_subscriber_delivered(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    good, bad = _Recorder(), _Failing()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=good)
    registry.register("pager", event_types={"ApprovalRequested"}, handler=bad)
    event = _approval_event()
    created = await emit(db_session, event, registry)
    await db_session.commit()
    assert set(created) == {"slack", "pager"}

    await relay_once(db_session, registry, now=utcnow(), rng=_SEED)
    await db_session.commit()
    # slack delivered, pager failed → not fully published.
    assert await _published_at(db_session, event.event_id) is None

    # Make pager succeed and advance past its backoff.
    registry.register("pager", event_types={"ApprovalRequested"}, handler=good)
    await relay_once(db_session, registry, now=utcnow() + timedelta(hours=2), rng=_SEED)
    await db_session.commit()
    assert await _published_at(db_session, event.event_id) is not None


async def test_new_subscriber_does_not_receive_old_events(db_session: AsyncSession) -> None:
    registry = SubscriberRegistry()
    slack = _Recorder()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=slack)
    event = _approval_event()
    await emit(db_session, event, registry)
    await db_session.commit()

    # Register a new subscriber AFTER the event was emitted.
    pager = _Recorder()
    registry.register("pager", event_types={"ApprovalRequested"}, handler=pager)

    await relay_once(db_session, registry, now=utcnow(), rng=_SEED)
    await db_session.commit()

    assert slack.received == [event.event_id]
    assert pager.received == []  # no delivery row was ever created for pager
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(EventDelivery)
            .where(EventDelivery.event_id == event.event_id)
        )
    ).scalar_one()
    assert count == 1
