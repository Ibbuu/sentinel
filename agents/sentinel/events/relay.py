"""The outbox relay (ADR 0004 amendment §Revised relay loop).

Delivers each ``(event, subscriber)`` pair independently: on success mark
delivered; on failure retry with exponential backoff + jitter; after
:data:`DEAD_LETTER_THRESHOLD` attempts, dead-letter it (loud log, excluded
from future polls). After each pass, ``events.published_at`` is set for
events whose every delivery has succeeded.

The relay is a **system worker**, not a tenant-scoped query — it processes
pending deliveries across all tenants. That is a deliberate, documented
exception to the repository tenant-scoping discipline (ADR 0004 §1).

Dispatch happens inside the poll transaction, holding ``FOR UPDATE OF
event_deliveries`` locks on the claimed rows. ``SKIP LOCKED`` means a
concurrent relay never contends; the tradeoff is that a slow subscriber
holds its row's lock for the dispatch duration — acceptable for
single-instance Phase 1.
"""

import asyncio
import contextlib
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Event as EventRow
from sentinel.db.models import EventDelivery
from sentinel.events.envelope import utcnow
from sentinel.events.outbox import to_envelope
from sentinel.events.registry import SubscriberRegistry
from sentinel.log import get_logger

log = get_logger(__name__)

DEAD_LETTER_THRESHOLD = 10
BASE_BACKOFF_SECONDS = 60
MAX_BACKOFF_SECONDS = 3600
JITTER_FRACTION = 0.2
BATCH_SIZE = 100
POLL_INTERVAL_SECONDS = 1.0

_default_rng = random.Random()


def compute_next_attempt(
    attempts: int, *, now: datetime, rng: random.Random = _default_rng
) -> datetime:
    """Exponential backoff with ±20% jitter (ADR 0004 amendment §Backoff):
    ``next = now + min(60s * 2^attempts, 1h) ± 20%``."""

    base = min(BASE_BACKOFF_SECONDS * (2**attempts), MAX_BACKOFF_SECONDS)
    jitter = base * JITTER_FRACTION * (2 * rng.random() - 1)
    return now + timedelta(seconds=base + jitter)


@dataclass
class RelayStats:
    delivered: int = 0
    retried: int = 0
    dead_lettered: int = 0


async def relay_once(
    session: AsyncSession,
    registry: SubscriberRegistry,
    *,
    now: datetime | None = None,
    rng: random.Random = _default_rng,
    batch_size: int = BATCH_SIZE,
) -> RelayStats:
    """Process one batch of due deliveries. Runs in the caller's
    transaction; the caller commits."""

    now = now or utcnow()
    stmt = (
        select(EventDelivery, EventRow)
        .join(EventRow, EventRow.event_id == EventDelivery.event_id)
        .where(EventDelivery.status == "pending", EventDelivery.next_attempt_at <= now)
        .order_by(EventDelivery.next_attempt_at)
        .limit(batch_size)
        .with_for_update(skip_locked=True, of=EventDelivery)
    )
    rows = (await session.execute(stmt)).all()

    stats = RelayStats()
    for delivery, event_row in rows:
        subscriber = registry.get(delivery.subscriber)
        try:
            if subscriber is None:
                raise LookupError(f"no handler registered for subscriber {delivery.subscriber!r}")
            await subscriber.handler.on_event(to_envelope(event_row))
        except Exception as exc:  # noqa: BLE001 — the relay must survive any subscriber error
            attempts = delivery.attempts + 1
            delivery.attempts = attempts
            delivery.last_error = str(exc)
            if attempts >= DEAD_LETTER_THRESHOLD:
                delivery.status = "dead_lettered"
                delivery.dead_lettered_at = now
                stats.dead_lettered += 1
                log.error(
                    "event.delivery.dead_lettered",
                    event_id=str(delivery.event_id),
                    subscriber=delivery.subscriber,
                    attempts=attempts,
                    last_error=str(exc),
                )
            else:
                delivery.next_attempt_at = compute_next_attempt(attempts, now=now, rng=rng)
                stats.retried += 1
                log.warning(
                    "event.delivery.retry",
                    event_id=str(delivery.event_id),
                    subscriber=delivery.subscriber,
                    attempts=attempts,
                    last_error=str(exc),
                )
        else:
            delivery.status = "delivered"
            delivery.delivered_at = now
            stats.delivered += 1

    await session.flush()
    await _mark_fully_published(session, now)
    await session.flush()
    return stats


async def _mark_fully_published(session: AsyncSession, now: datetime) -> None:
    """Set ``published_at`` on events whose every delivery has succeeded.

    Best-effort and separate from the per-pair updates, so a partial batch
    still makes progress. An event with a still-pending or dead-lettered
    delivery stays unpublished — ``published_at`` means *fully* delivered.
    """

    undelivered = (
        select(EventDelivery.event_id)
        .where(
            EventDelivery.event_id == EventRow.event_id,
            EventDelivery.status != "delivered",
        )
        .exists()
    )
    stmt = (
        update(EventRow)
        .where(EventRow.published_at.is_(None), ~undelivered)
        .values(published_at=now)
    )
    await session.execute(stmt)


async def run_relay(
    session_factory: async_sessionmaker[AsyncSession],
    registry: SubscriberRegistry,
    *,
    stop: asyncio.Event,
    interval: float = POLL_INTERVAL_SECONDS,
) -> None:
    """Run the relay until ``stop`` is set, polling every ``interval`` seconds.
    Each pass is its own transaction; a pass that errors is logged and the
    loop continues."""

    while not stop.is_set():
        try:
            async with session_factory() as session, session.begin():
                await relay_once(session, registry)
        except Exception:  # noqa: BLE001 — the loop must outlive a bad pass
            log.exception("event.relay.pass_failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
