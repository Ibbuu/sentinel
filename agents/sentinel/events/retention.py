"""Events retention: archive aged events to S3, then delete (ADR 0004
amendment §Retention/cleanup).

Runs as an in-process daily task. Events older than 90 days are written to
``s3://<bucket>/events-archive/{tenant_id}/{YYYY-MM}/{event_id}.jsonl`` and
then deleted; the FK cascade drops their delivery rows. Idempotent on
restart: the S3 write uses a deterministic key (overwrite-safe), and a crash
before the DELETE commits just means the next run re-archives and deletes.

Like the relay, this is a **system worker** rather than a repository query.
Under SHIC (ADR 0015) a deployment holds one tenant, so it binds
``app.tenant_id`` to that tenant before touching ``events`` — satisfying the
fail-closed row-level security from migration 0006 (ADR 0017 §5). The
``tenant_id`` argument is the seam a future multi-tenant (SAIC) run would
iterate over.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Event as EventRow
from sentinel.events.envelope import Event, utcnow
from sentinel.events.outbox import to_envelope
from sentinel.log import get_logger

log = get_logger(__name__)

RETENTION_DAYS = 90
ARCHIVE_BATCH_SIZE = 500


class Archiver(Protocol):
    async def archive(self, *, key: str, body: bytes) -> None:
        """Persist ``body`` at ``key``. Must be overwrite-safe for the same
        key so the retention job stays idempotent on restart."""
        ...


class S3Archiver:
    """Writes archive objects to S3. boto3 is imported lazily so importing
    this module (e.g. in tests using a fake archiver) needs no AWS deps."""

    def __init__(
        self, bucket: str, *, region_name: str | None = None, client: Any | None = None
    ) -> None:
        if client is None:
            import boto3

            client = boto3.client("s3", region_name=region_name)
        self._client = client
        self._bucket = bucket

    async def archive(self, *, key: str, body: bytes) -> None:
        # boto3 is blocking; run it off the event loop.
        await asyncio.to_thread(self._client.put_object, Bucket=self._bucket, Key=key, Body=body)


def archive_key(event: Event) -> str:
    return f"events-archive/{event.tenant_id}/{event.occurred_at:%Y-%m}/{event.event_id}.jsonl"


@dataclass
class RetentionStats:
    archived: int = 0
    oldest_remaining: datetime | None = None


async def archive_old_events(
    session: AsyncSession,
    archiver: Archiver,
    tenant_id: UUID,
    *,
    now: datetime | None = None,
    retention_days: int = RETENTION_DAYS,
    batch_size: int = ARCHIVE_BATCH_SIZE,
) -> RetentionStats:
    """Archive-then-delete events older than ``retention_days``.

    Archive failures propagate (the caller's transaction rolls back, leaving
    rows for the next run) — deletes never outrun a successful archive. Binds
    ``app.tenant_id`` for row-level security (ADR 0017 §5) as its first
    statement, so it runs inside the caller's transaction.
    """

    now = now or utcnow()
    cutoff = now - timedelta(days=retention_days)

    await session.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )

    stmt = (
        select(EventRow)
        .where(EventRow.created_at < cutoff)
        .order_by(EventRow.created_at)
        .limit(batch_size)
    )
    rows = (await session.execute(stmt)).scalars().all()

    stats = RetentionStats()
    for row in rows:
        event = to_envelope(row)
        body = (event.model_dump_json() + "\n").encode("utf-8")
        await archiver.archive(key=archive_key(event), body=body)
        await session.delete(row)  # cascades to event_deliveries
        await session.flush()
        stats.archived += 1

    oldest = (
        await session.execute(select(EventRow.created_at).order_by(EventRow.created_at).limit(1))
    ).scalar_one_or_none()
    stats.oldest_remaining = oldest

    log.info(
        "event.retention.run",
        archived=stats.archived,
        cutoff=cutoff.isoformat(),
        oldest_remaining=oldest.isoformat() if oldest is not None else None,
    )
    return stats
