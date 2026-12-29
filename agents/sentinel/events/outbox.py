"""The transactional outbox write helper (ADR 0004 §3 + amendment).

:func:`emit` inserts an event and one ``event_deliveries`` row per
*interested* subscriber, in the caller's transaction — so the event and its
delivery intents commit atomically with the domain change that produced
them. It does **not** commit; the caller owns the transaction boundary.

Also holds the envelope↔ORM mapping used by both the outbox and the relay.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.audit.record import event_audit_action
from sentinel.db.models import AuditStream, EventDelivery
from sentinel.db.models import Event as EventRow
from sentinel.db.repository import TenantScopedRepository
from sentinel.events.envelope import Event
from sentinel.events.registry import SubscriberRegistry


def to_event_row(event: Event, *, published_at: datetime | None) -> EventRow:
    """Map an envelope to its ``events`` ORM row. ``occurred_at`` is stored in
    ``created_at`` so the envelope round-trips exactly."""

    return EventRow(
        event_id=event.event_id,
        tenant_id=event.tenant_id,
        event_type=event.event_type,
        event_version=event.event_version,
        correlation_id=event.correlation_id,
        aggregate_type=event.aggregate_type,
        aggregate_id=event.aggregate_id,
        payload=event.payload,
        event_metadata=event.metadata,
        created_at=event.occurred_at,
        published_at=published_at,
    )


def to_envelope(row: EventRow) -> Event:
    """Reconstruct the envelope from an ``events`` ORM row (relay dispatch)."""

    return Event(
        event_id=row.event_id,
        event_type=row.event_type,
        event_version=row.event_version,
        tenant_id=row.tenant_id,
        correlation_id=row.correlation_id,
        aggregate_type=row.aggregate_type,
        aggregate_id=row.aggregate_id,
        occurred_at=row.created_at,
        payload=row.payload,
        metadata=row.event_metadata,
    )


async def emit(session: AsyncSession, event: Event, registry: SubscriberRegistry) -> list[str]:
    """Write ``event`` and a delivery row per interested subscriber.

    Returns the subscriber names a delivery row was created for. If no
    subscriber declared interest, the event is marked published on emit —
    there is nothing to deliver (ADR 0004 amendment). Runs inside the
    caller's transaction; does not commit.
    """

    matching = registry.matching(event.event_type)
    published_at = None if matching else event.occurred_at

    session.add(to_event_row(event, published_at=published_at))
    stream = (
        await session.execute(select(AuditStream).where(AuditStream.tenant_id == event.tenant_id))
    ).scalar_one_or_none()
    if stream is not None:
        repository = TenantScopedRepository(session, event.tenant_id)
        await repository.require_audit_checkpoint_fresh(timedelta(seconds=60))
        await repository.append_audit_action(event_audit_action(event=event))
    for subscriber in matching:
        session.add(
            EventDelivery(
                event_id=event.event_id,
                subscriber=subscriber.name,
                tenant_id=event.tenant_id,
                status="pending",
                attempts=0,
                next_attempt_at=event.occurred_at,
            )
        )
    await session.flush()
    return [subscriber.name for subscriber in matching]
