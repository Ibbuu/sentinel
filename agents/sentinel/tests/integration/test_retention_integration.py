"""Integration tests for the events retention job against real Postgres."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Event as EventRow
from sentinel.db.models import EventDelivery
from sentinel.events.envelope import utcnow
from sentinel.events.retention import archive_old_events
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


class _FakeArchiver:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.keys: list[str] = []

    async def archive(self, *, key: str, body: bytes) -> None:
        if self.fail:
            raise RuntimeError("s3 unavailable")
        self.keys.append(key)


def _old_event(days: int) -> EventRow:
    return EventRow(
        event_id=uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        event_type="IncidentClosed",
        event_version=1,
        correlation_id=uuid4(),
        aggregate_type="incident",
        aggregate_id=uuid4(),
        payload={},
        event_metadata={},
        created_at=utcnow() - timedelta(days=days),
    )


async def _event_count(session: AsyncSession, event_id: object) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(EventRow).where(EventRow.event_id == event_id)
        )
    ).scalar_one()


async def test_archives_and_deletes_aged_events(db_session: AsyncSession) -> None:
    old = _old_event(days=200)
    db_session.add(old)
    await db_session.commit()

    archiver = _FakeArchiver()
    stats = await archive_old_events(db_session, archiver, DEFAULT_TENANT_ID, now=utcnow())
    await db_session.commit()

    assert stats.archived == 1
    assert len(archiver.keys) == 1
    key = archiver.keys[0]
    assert key.startswith(f"events-archive/{old.tenant_id}/")
    assert key.endswith(f"{old.event_id}.jsonl")
    assert await _event_count(db_session, old.event_id) == 0


async def test_recent_events_are_untouched(db_session: AsyncSession) -> None:
    recent = _old_event(days=10)  # younger than the 90-day cutoff
    db_session.add(recent)
    await db_session.commit()

    stats = await archive_old_events(db_session, _FakeArchiver(), DEFAULT_TENANT_ID, now=utcnow())
    await db_session.commit()

    assert stats.archived == 0
    assert await _event_count(db_session, recent.event_id) == 1


async def test_retention_is_idempotent_on_restart(db_session: AsyncSession) -> None:
    db_session.add(_old_event(days=200))
    await db_session.commit()

    await archive_old_events(db_session, _FakeArchiver(), DEFAULT_TENANT_ID, now=utcnow())
    await db_session.commit()

    # Second run finds nothing left to do.
    stats = await archive_old_events(db_session, _FakeArchiver(), DEFAULT_TENANT_ID, now=utcnow())
    await db_session.commit()
    assert stats.archived == 0


async def test_archive_failure_leaves_the_row(db_session: AsyncSession) -> None:
    old = _old_event(days=200)
    # Capture the id now: rollback (below) expires every ORM object, so reading
    # old.event_id afterwards would trigger a sync lazy-load in async context.
    event_id = old.event_id
    db_session.add(old)
    await db_session.commit()

    with pytest.raises(RuntimeError):
        await archive_old_events(
            db_session, _FakeArchiver(fail=True), DEFAULT_TENANT_ID, now=utcnow()
        )
    await db_session.rollback()

    assert await _event_count(db_session, event_id) == 1


async def test_delete_cascades_to_delivery_rows(db_session: AsyncSession) -> None:
    old = _old_event(days=200)
    db_session.add(old)
    await db_session.flush()
    db_session.add(
        EventDelivery(
            event_id=old.event_id,
            subscriber="slack",
            tenant_id=old.tenant_id,
            status="delivered",
            attempts=1,
            next_attempt_at=utcnow(),
        )
    )
    await db_session.commit()

    await archive_old_events(db_session, _FakeArchiver(), DEFAULT_TENANT_ID, now=utcnow())
    await db_session.commit()

    remaining = (
        await db_session.execute(
            select(func.count())
            .select_from(EventDelivery)
            .where(EventDelivery.event_id == old.event_id)
        )
    ).scalar_one()
    assert remaining == 0
