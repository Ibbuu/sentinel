"""Dedicated Postgres advisory-lock coordination against real Postgres."""

import asyncio
from uuid import uuid4

import psycopg
import pytest

from sentinel.ha.leadership import PostgresLeadership
from sentinel.tests.integration.leadership_helpers import acquire_after_loss

pytestmark = pytest.mark.integration


async def test_two_contenders_and_release(postgres_url: str) -> None:
    tenant_id = uuid4()
    async with PostgresLeadership(postgres_url, tenant_id, probe_interval=0.1) as first:
        async with PostgresLeadership(postgres_url, tenant_id, probe_interval=0.1) as second:
            assert await first.try_acquire()
            assert not await second.try_acquire()
            with pytest.raises(RuntimeError, match="already acquired"):
                await first.try_acquire()
        async with PostgresLeadership(postgres_url, uuid4(), probe_interval=0.1) as other:
            assert await other.try_acquire()
    async with PostgresLeadership(postgres_url, tenant_id, probe_interval=0.1) as successor:
        assert await successor.try_acquire()


async def test_server_terminated_session_signals_loss_and_successor_acquires(
    postgres_url: str,
) -> None:
    tenant_id = uuid4()
    async with PostgresLeadership(postgres_url, tenant_id, probe_interval=0.1) as leader:
        assert await leader.try_acquire()
        stop = asyncio.Event()
        watcher = asyncio.create_task(leader.wait_for_loss(stop))
        raw_url = postgres_url.replace("+psycopg", "")
        async with await psycopg.AsyncConnection.connect(raw_url, autocommit=True) as conn:
            await conn.execute("SELECT pg_terminate_backend(%s)", (leader.backend_pid,))
        assert await asyncio.wait_for(watcher, timeout=10)
        async with PostgresLeadership(postgres_url, tenant_id, probe_interval=0.1) as successor:
            await acquire_after_loss(successor)
