"""Fenced, ordered checkpoint dispatch; opt-in runtime integration."""

import asyncio
import contextlib
import logging
import math
from datetime import timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.collector import AuditCheckpoint, AuditCollectorError
from sentinel.audit.record import AuditReconciliation
from sentinel.ha.fencing import fenced_tenant_scoped
from sentinel.ha.token import LeadershipToken

log = logging.getLogger(__name__)


class CheckpointCollector(Protocol):
    async def send(self, checkpoint: AuditCheckpoint) -> None: ...


class CollectorHeadReader(Protocol):
    async def read_head(self, tenant_id: UUID, stream_id: UUID) -> AuditCheckpoint | None: ...


class ReconciledCollector(CheckpointCollector, CollectorHeadReader, Protocol):
    pass


class AuditMetrics(Protocol):
    audit_checkpoint_deliveries: Any
    audit_backlog_records: Any


async def reconcile_collector_head(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    stream_id: UUID,
    collector: CollectorHeadReader,
) -> AuditReconciliation:
    """Compare a freshly read head under a fenced, locked local snapshot."""
    head = await collector.read_head(token.tenant_id, stream_id)
    async with fenced_tenant_scoped(factory, token) as (_, repo):
        if head is None:
            return await repo.reconcile_empty_audit_stream(stream_id)
        return await repo.reconcile_audit_checkpoint(head)


async def prepare_audit_startup(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    stream_id: UUID,
    collector: CollectorHeadReader,
) -> AuditReconciliation:
    """Reconcile startup, initializing only a locally absent stream for an empty collector."""
    head = await collector.read_head(token.tenant_id, stream_id)
    async with fenced_tenant_scoped(factory, token) as (_, repo):
        if head is None:
            await repo.initialize_audit_stream(stream_id)
            report = await repo.reconcile_empty_audit_stream(stream_id)
        else:
            report = await repo.reconcile_audit_checkpoint(head)
        await repo.require_audit_checkpoint_fresh(timedelta(seconds=60))
        return report


async def dispatch_next_checkpoint(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    collector: CheckpointCollector,
) -> bool:
    """Send one checkpoint outside DB locks, then fence and persist its acknowledgement."""
    async with fenced_tenant_scoped(factory, token) as (_, repo):
        checkpoint = await repo.next_audit_checkpoint()
    if checkpoint is None:
        return False
    await collector.send(checkpoint)
    async with fenced_tenant_scoped(factory, token) as (_, repo):
        await repo.acknowledge_audit_checkpoint(checkpoint)
    return True


async def run_checkpoint_dispatcher(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    collector: CheckpointCollector,
    stop: asyncio.Event,
    *,
    idle_interval: float = 1,
    retry_interval: float = 2,
    metrics: AuditMetrics | None = None,
) -> None:
    """Retry transport failures; propagate fencing and database errors to the supervisor."""
    if not all(math.isfinite(value) and value > 0 for value in (idle_interval, retry_interval)):
        raise ValueError("audit dispatcher intervals must be finite and positive")
    while not stop.is_set():
        try:
            dispatched = await dispatch_next_checkpoint(factory, token, collector)
        except AuditCollectorError as exc:
            if not exc.retryable:
                raise
            log.warning("audit.checkpoint_delivery_failed")
            if metrics is not None:
                metrics.audit_checkpoint_deliveries.labels(outcome="failed").inc()
            delay = retry_interval
        else:
            if dispatched:
                if metrics is not None:
                    metrics.audit_checkpoint_deliveries.labels(outcome="delivered").inc()
                continue
            delay = idle_interval
        if metrics is not None:
            async with fenced_tenant_scoped(factory, token) as (_, repo):
                metrics.audit_backlog_records.set(await repo.audit_uncheckpointed_count())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=delay)


async def run_reconciled_checkpoint_dispatcher(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    stream_id: UUID,
    collector: ReconciledCollector,
    stop: asyncio.Event,
    *,
    idle_interval: float = 1,
    retry_interval: float = 2,
    metrics: AuditMetrics | None = None,
) -> None:
    """Reconcile before dispatch; callers must supervise leadership and shutdown."""
    await reconcile_collector_head(factory, token, stream_id, collector)
    await run_checkpoint_dispatcher(
        factory,
        token,
        collector,
        stop,
        idle_interval=idle_interval,
        retry_interval=retry_interval,
        metrics=metrics,
    )
