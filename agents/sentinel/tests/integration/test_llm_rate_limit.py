"""Shared request and concurrency limits across fenced sessions."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import LLMRatePermit
from sentinel.db.repository import tenant_scoped
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def test_concurrent_acquisitions_do_not_oversubscribe(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def acquire() -> bool:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            return await repo.acquire_llm_permit(
                run_id=uuid4(), max_per_minute=10, max_concurrent=1, lease_seconds=60
            )

    results = await asyncio.gather(*[acquire() for _ in range(5)])
    assert results.count(True) == 1
    assert results.count(False) == 4


async def test_release_frees_concurrency_but_preserves_minute_limit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second, third = uuid4(), uuid4(), uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.acquire_llm_permit(
            run_id=first, max_per_minute=2, max_concurrent=1, lease_seconds=60
        )
        assert not await repo.acquire_llm_permit(
            run_id=second, max_per_minute=2, max_concurrent=1, lease_seconds=60
        )
        await repo.release_llm_permit(first)
        assert await repo.acquire_llm_permit(
            run_id=second, max_per_minute=2, max_concurrent=1, lease_seconds=60
        )
        await repo.release_llm_permit(second)
        assert not await repo.acquire_llm_permit(
            run_id=third, max_per_minute=2, max_concurrent=1, lease_seconds=60
        )


async def test_expired_permits_cannot_be_renewed_or_replayed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first, second = uuid4(), uuid4()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        assert await repo.acquire_llm_permit(
            run_id=first, max_per_minute=3, max_concurrent=1, lease_seconds=60
        )
        assert await repo.renew_llm_permit(first, lease_seconds=60)
        await session.execute(
            update(LLMRatePermit)
            .where(LLMRatePermit.run_id == first, LLMRatePermit.tenant_id == DEFAULT_TENANT_ID)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        assert not await repo.renew_llm_permit(first, lease_seconds=60)
        with pytest.raises(ValueError, match="expired"):
            await repo.acquire_llm_permit(
                run_id=first, max_per_minute=3, max_concurrent=1, lease_seconds=60
            )
        assert await repo.acquire_llm_permit(
            run_id=second, max_per_minute=3, max_concurrent=1, lease_seconds=60
        )
