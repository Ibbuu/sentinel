"""Durable, tenant-scoped accounting of model calls."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import LLMUsage
from sentinel.db.repository import LLMUsageConflict, tenant_scoped
from sentinel.llm_usage import ModelPrices, parse_usage
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def test_usage_is_idempotent_and_reports_unknowns(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    prices = ModelPrices(input_per_million=Decimal("2"), output_per_million=Decimal("10"))
    known_id, unknown_id = uuid4(), uuid4()
    usage = parse_usage({"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200})
    assert usage is not None
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        for run_id in (known_id, unknown_id):
            await repo.start_llm_usage(
                run_id=run_id, epoch=1, provider="openai", model="model", prices=prices
            )
        await repo.start_llm_usage(
            run_id=known_id, epoch=1, provider="openai", model="model", prices=prices
        )
        await repo.complete_llm_usage(known_id, usage)
        await repo.complete_llm_usage(known_id, usage)
        await repo.mark_llm_usage_unknown(unknown_id, "missing_usage")
        await repo.mark_llm_usage_unknown(unknown_id, "missing_usage")
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))

    assert snapshot.input_tokens == 1000
    assert snapshot.output_tokens == 200
    assert snapshot.estimated_cost_usd == Decimal("0.004000000000")
    assert snapshot.completed_calls == 1
    assert snapshot.unknown_calls == 1
    assert snapshot.unpriced_calls == 0
    assert snapshot.pending_calls == 0


async def test_usage_month_and_leadership_recovery(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    prices = ModelPrices(input_per_million=Decimal("1"), output_per_million=Decimal("1"))
    earlier, current = uuid4(), uuid4()
    now = datetime.now(UTC)
    last_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        await repo.start_llm_usage(
            run_id=earlier, epoch=1, provider="openai", model="model", prices=prices
        )
        earlier_row = await session.get(
            LLMUsage, {"tenant_id": DEFAULT_TENANT_ID, "run_id": earlier}
        )
        assert earlier_row is not None
        earlier_row.started_at = last_month
        await repo.start_llm_usage(
            run_id=current, epoch=2, provider="openai", model="model", prices=prices
        )
        assert await repo.recover_llm_usage(current_epoch=2) == 1
        snapshot = await repo.monthly_llm_usage(now)
        previous = await repo.monthly_llm_usage(last_month)
    assert snapshot.unknown_calls == 0
    assert snapshot.pending_calls == 1
    assert previous.unknown_calls == 1
    assert previous.pending_calls == 0


async def test_unpriced_usage_and_conflicting_replays(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id = uuid4()
    usage = parse_usage({"input_tokens": 10, "output_tokens": 2, "total_tokens": 12})
    different = parse_usage({"input_tokens": 11, "output_tokens": 2, "total_tokens": 13})
    assert usage is not None and different is not None
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.start_llm_usage(
            run_id=run_id, epoch=1, provider="openai", model="model", prices=None
        )
        await repo.complete_llm_usage(run_id, usage)
        with pytest.raises(LLMUsageConflict):
            await repo.complete_llm_usage(run_id, different)
        with pytest.raises(LLMUsageConflict):
            await repo.mark_llm_usage_unknown(run_id, "model_error")
        with pytest.raises(LLMUsageConflict):
            await repo.start_llm_usage(
                run_id=run_id, epoch=1, provider="openai", model="model", prices=None
            )
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
    assert snapshot.completed_calls == snapshot.unpriced_calls == 1
    assert snapshot.input_tokens == 10
    assert snapshot.estimated_cost_usd == 0
