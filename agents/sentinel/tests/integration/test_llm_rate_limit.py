"""Shared request and concurrency limits across fenced sessions."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import LeadershipEpoch, LLMRatePermit
from sentinel.db.repository import tenant_scoped
from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.token import LeadershipToken
from sentinel.llm_rate_limit import LLMRateLimiter, LLMRateLimitTimeout
from sentinel.metrics import RuntimeMetrics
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


async def test_rate_limit_rejects_before_model_is_invoked(
    session_factory: async_sessionmaker[AsyncSession], make_chat_model
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=1,
        max_concurrent=1,
        wait_seconds=0.15,
        metrics=RuntimeMetrics(),
    )
    model = make_chat_model([AIMessage(content="one"), AIMessage(content="two")])
    await limiter.invoke(model, [HumanMessage(content="one")])
    with pytest.raises(LLMRateLimitTimeout):
        await limiter.invoke(model, [HumanMessage(content="two")])
    assert model.i == 1


async def test_rate_limit_fails_open_on_unavailable_state(
    session_factory: async_sessionmaker[AsyncSession], make_chat_model, monkeypatch, capsys
) -> None:
    @asynccontextmanager
    async def unavailable(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise OSError("sensitive database details")
        yield

    monkeypatch.setattr("sentinel.llm_rate_limit.fenced_tenant_scoped", unavailable)
    metrics = RuntimeMetrics()
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=1,
        max_concurrent=1,
        wait_seconds=1,
        metrics=metrics,
    )
    model = make_chat_model([AIMessage(content="ok")])
    assert (await limiter.invoke(model, [HumanMessage(content="private")])).content == "ok"
    assert b"sentinel_llm_rate_state_failures_total 1.0" in metrics.render(serving=True)
    logs = capsys.readouterr().out
    assert "llm.rate_state_unavailable" in logs
    assert "sensitive database details" not in logs


async def test_stale_leader_does_not_fail_open(
    session_factory: async_sessionmaker[AsyncSession], make_chat_model
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=2))
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=1,
        max_concurrent=1,
        wait_seconds=1,
        metrics=RuntimeMetrics(),
    )
    model = make_chat_model([AIMessage(content="must not run")])
    with pytest.raises(StaleLeadership):
        await limiter.invoke(model, [HumanMessage(content="test")])
    assert model.i == 0


async def test_cancellation_releases_permit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=5,
        max_concurrent=1,
        wait_seconds=1,
        metrics=RuntimeMetrics(),
    )
    started = asyncio.Event()

    async def blocked(messages: Any) -> BaseMessage:
        started.set()
        await asyncio.Event().wait()
        return AIMessage(content="unexpected")

    task = asyncio.create_task(limiter.invoke(RunnableLambda(blocked), [HumanMessage(content="x")]))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        assert await repo.acquire_llm_permit(
            run_id=uuid4(), max_per_minute=5, max_concurrent=1, lease_seconds=60
        )


async def test_long_call_renews_lease_and_keeps_concurrency_reserved(
    session_factory: async_sessionmaker[AsyncSession], make_chat_model, monkeypatch
) -> None:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    monkeypatch.setattr("sentinel.llm_rate_limit._LEASE_SECONDS", 2)
    monkeypatch.setattr("sentinel.llm_rate_limit._HEARTBEAT_SECONDS", 0.2)
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=5,
        max_concurrent=1,
        wait_seconds=1,
        metrics=RuntimeMetrics(),
    )
    started, finish = asyncio.Event(), asyncio.Event()

    async def blocked(messages: Any) -> BaseMessage:
        started.set()
        await finish.wait()
        return AIMessage(content="finished")

    task = asyncio.create_task(limiter.invoke(RunnableLambda(blocked), [HumanMessage(content="x")]))
    try:
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(2.2)
        model = make_chat_model([AIMessage(content="second")])
        with pytest.raises(LLMRateLimitTimeout):
            await limiter.invoke(model, [HumanMessage(content="y")])
        assert model.i == 0
    finally:
        finish.set()
        await task


async def test_saturated_deadline_does_not_fail_open_on_slow_retry(
    session_factory: async_sessionmaker[AsyncSession], make_chat_model, monkeypatch
) -> None:
    attempts = 0

    class SlowRepository:
        async def acquire_llm_permit(self, **kwargs: Any) -> bool:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return False
            await asyncio.sleep(10)
            return True

    @asynccontextmanager
    async def slow_scope(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        yield None, SlowRepository()

    monkeypatch.setattr("sentinel.llm_rate_limit.fenced_tenant_scoped", slow_scope)
    monkeypatch.setattr("sentinel.llm_rate_limit._RETRY_SECONDS", 0.01)
    limiter = LLMRateLimiter(
        factory=session_factory,
        token=LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1),
        max_per_minute=1,
        max_concurrent=1,
        wait_seconds=0.1,
        metrics=RuntimeMetrics(),
    )
    model = make_chat_model([AIMessage(content="not admitted")])
    with pytest.raises(LLMRateLimitTimeout):
        await limiter.invoke(model, [HumanMessage(content="test")])
    assert model.i == 0
