"""Exercise the isolated audit dispatch worker with Postgres and a volatile collector."""

import asyncio
import json
import math
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.collector import AuditCollectorClient, AuditCollectorError
from sentinel.audit.dispatch import run_checkpoint_dispatcher, run_reconciled_checkpoint_dispatcher
from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import AuditLedgerConflict, tenant_scoped
from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.token import LeadershipToken
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_audit_checkpoint_dispatch import (
    TOKEN,
    enrolled_collector,
    setup_stream,
)
from sentinel.tests.integration.test_audit_ledger import action
from sentinel.tests.unit.audit_collector_reference import ReferenceCollector

pytestmark = pytest.mark.integration


async def test_worker_retries_lost_ack_and_drains_in_order(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    stop = asyncio.Event()
    attempts = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        response = await reference.handle(request)
        attempts += 1
        if attempts == 1:
            raise httpx.ReadError("lost response")
        if attempts == 3:
            stop.set()
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        await asyncio.wait_for(
            run_checkpoint_dispatcher(
                session_factory, token, client, stop, idle_interval=0.01, retry_interval=0.01
            ),
            5,
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.next_audit_checkpoint() is None
    records = next(iter(reference.records.values()))
    assert [record.sequence for record in records] == [1, 2]
    assert "audit.checkpoint_delivery_failed" in caplog.text
    assert TOKEN not in caplog.text


async def test_worker_stale_leader_stops_instead_of_retrying(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)

    async def transport(request: httpx.Request) -> httpx.Response:
        response = await reference.handle(request)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
            await session.execute(text("UPDATE leadership_epochs SET epoch = 2"))
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        with pytest.raises(StaleLeadership):
            await asyncio.wait_for(
                run_checkpoint_dispatcher(
                    session_factory, token, client, asyncio.Event(), retry_interval=0.01
                ),
                5,
            )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        checkpoint = await repo.next_audit_checkpoint()
        assert checkpoint is not None and checkpoint.sequence == 1


async def test_worker_propagates_ledger_corruption(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(text("DELETE FROM audit_records WHERE sequence = 1"))
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditLedgerConflict, match="missing"):
            await run_checkpoint_dispatcher(session_factory, token, client, asyncio.Event())
    assert not reference.records


async def test_worker_stops_during_outage_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    stop = asyncio.Event()
    attempts = 0

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        stop.set()
        return httpx.Response(503)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        await asyncio.wait_for(
            run_checkpoint_dispatcher(session_factory, token, client, stop, retry_interval=30),
            5,
        )
    assert attempts == 1
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        checkpoint = await repo.next_audit_checkpoint()
        assert checkpoint is not None and checkpoint.sequence == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409])
async def test_worker_surfaces_permanent_collector_rejections(
    session_factory: async_sessionmaker[AsyncSession], status: int
) -> None:
    token = await setup_stream(session_factory)
    attempts = 0

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        with pytest.raises(AuditCollectorError, match=f"HTTP {status}"):
            await asyncio.wait_for(
                run_checkpoint_dispatcher(
                    session_factory, token, client, asyncio.Event(), retry_interval=0.01
                ),
                5,
            )
    assert attempts == 1
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        checkpoint = await repo.next_audit_checkpoint()
        assert checkpoint is not None and checkpoint.sequence == 1


async def test_worker_idle_wait_wakes_after_new_record(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    stop = asyncio.Event()
    caught_up = asyncio.Event()
    attempts = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        response = await reference.handle(request)
        attempts += 1
        if attempts == 2:
            caught_up.set()
        if attempts == 3:
            stop.set()
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(transport),
    ) as client:
        worker = asyncio.create_task(
            run_checkpoint_dispatcher(
                session_factory, token, client, stop, idle_interval=0.01, retry_interval=0.01
            )
        )
        try:
            await asyncio.wait_for(caught_up.wait(), 5)
            async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
                await repo.append_audit_action(action())
            await asyncio.wait_for(worker, 5)
        finally:
            stop.set()
            await asyncio.gather(worker, return_exceptions=True)
    assert [record.sequence for record in next(iter(reference.records.values()))] == [1, 2, 3]


@pytest.mark.parametrize("interval", [0.0, -1.0, math.nan, math.inf])
async def test_worker_rejects_invalid_intervals(
    session_factory: async_sessionmaker[AsyncSession], interval: float
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        for kwargs in ({"idle_interval": interval}, {"retry_interval": interval}):
            with pytest.raises(ValueError, match="intervals"):
                await run_checkpoint_dispatcher(
                    session_factory, token, client, asyncio.Event(), **kwargs
                )


async def test_reconciled_worker_requires_enrolled_stream_and_resumes_lost_ack(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await setup_stream(session_factory)
    reference = await enrolled_collector(session_factory)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            first = await repo.next_audit_checkpoint()
            assert first is not None
        await client.send(first)
        stop = asyncio.Event()

        async def shutdown_on_second(request: httpx.Request) -> httpx.Response:
            response = await reference.handle(request)
            if request.method == "POST" and json.loads(request.content)["sequence"] == 2:
                stop.set()
            return response

        async with AuditCollectorClient(
            "https://collector.example/checkpoints",
            SecretStr(TOKEN),
            transport=httpx.MockTransport(shutdown_on_second),
        ) as worker_client:
            await asyncio.wait_for(
                run_reconciled_checkpoint_dispatcher(
                    session_factory,
                    token,
                    first.stream_id,
                    worker_client,
                    stop,
                    idle_interval=0.01,
                    retry_interval=0.01,
                ),
                5,
            )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.next_audit_checkpoint() is None


async def test_reconciled_worker_rejects_missing_or_mismatched_collector(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    stream_id = uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        await repo.initialize_audit_stream(stream_id)
    reference = ReferenceCollector(TOKEN, DEFAULT_TENANT_ID)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditCollectorError, match="404"):
            await run_reconciled_checkpoint_dispatcher(
                session_factory, token, stream_id, client, asyncio.Event()
            )
        reference.enroll(uuid4())
        with pytest.raises(AuditCollectorError, match="identity"):
            await run_reconciled_checkpoint_dispatcher(
                session_factory, token, stream_id, client, asyncio.Event()
            )
