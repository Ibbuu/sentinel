"""Warn-only UTC monthly budget snapshots from the usage ledger."""

import asyncio
import contextlib
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.config import Settings
from sentinel.ha.fencing import fenced_tenant_scoped
from sentinel.ha.token import LeadershipToken
from sentinel.llm_usage import ModelPrices, MonthlyUsage
from sentinel.log import get_logger
from sentinel.metrics import RuntimeMetrics

log = get_logger(__name__)


def configured_prices(settings: Settings) -> ModelPrices:
    if settings.llm_input_price is None or settings.llm_output_price is None:
        raise ValueError("LLM budget model prices are missing")
    return ModelPrices(
        input_per_million=settings.llm_input_price,
        output_per_million=settings.llm_output_price,
        cache_read_per_million=settings.llm_cache_read_price,
        cache_creation_per_million=settings.llm_cache_creation_price,
    )


def configured_model_prices(settings: Settings) -> dict[str, ModelPrices]:
    default_model = (
        settings.openai_model if settings.llm_provider == "openai" else settings.anthropic_model
    )
    prices = {default_model: configured_prices(settings)}
    for model, config in settings.llm_model_prices.items():
        if model not in settings.llm_node_models.values():
            continue
        prices[model] = ModelPrices(
            input_per_million=config.input_per_million,
            output_per_million=config.output_per_million,
            cache_read_per_million=config.cache_read_per_million,
            cache_creation_per_million=config.cache_creation_per_million,
        )
    return prices


def budget_status(snapshot: MonthlyUsage, settings: Settings) -> dict[str, object]:
    token_limit = settings.llm_monthly_token_limit
    usd_limit = settings.llm_monthly_usd_limit
    fraction = settings.llm_warning_fraction
    if token_limit is None or usd_limit is None or fraction is None:
        raise ValueError("LLM budget limits are missing")
    tokens = snapshot.input_tokens + snapshot.output_tokens
    return {
        "period_start": snapshot.period_start,
        "period_end": snapshot.period_end,
        "input_tokens": snapshot.input_tokens,
        "output_tokens": snapshot.output_tokens,
        "estimated_cost_usd": str(snapshot.estimated_cost_usd),
        "token_limit": token_limit,
        "usd_limit": str(usd_limit),
        "warning_fraction": str(fraction),
        "token_warning": Decimal(tokens) >= Decimal(token_limit) * fraction,
        "spend_warning": snapshot.estimated_cost_usd >= usd_limit * fraction,
        "completed_calls": snapshot.completed_calls,
        "unpriced_calls": snapshot.unpriced_calls,
        "unknown_calls": snapshot.unknown_calls,
        "pending_calls": snapshot.pending_calls,
        "accounting_may_be_incomplete": True,
    }


async def run_budget_monitor(
    factory: async_sessionmaker[AsyncSession],
    token: LeadershipToken,
    settings: Settings,
    metrics: RuntimeMetrics,
    stop: asyncio.Event,
) -> None:
    previous: tuple[object, ...] | None = None
    while not stop.is_set():
        try:
            async with asyncio.timeout(5):
                async with fenced_tenant_scoped(factory, token) as (_, repo):
                    await repo.recover_llm_usage(current_epoch=token.epoch)
                    snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
            status = budget_status(snapshot, settings)
            metrics.llm_budget_tokens.set(snapshot.input_tokens + snapshot.output_tokens)
            metrics.llm_budget_usd.set(float(snapshot.estimated_cost_usd))
            metrics.llm_budget_warning.labels(kind="tokens").set(int(bool(status["token_warning"])))
            metrics.llm_budget_warning.labels(kind="spend").set(int(bool(status["spend_warning"])))
            metrics.llm_budget_uncertain.set(
                snapshot.pending_calls + snapshot.unknown_calls + snapshot.unpriced_calls
            )
            metrics.llm_budget_updated.set_to_current_time()
            state = (
                status["period_start"],
                status["token_warning"],
                status["spend_warning"],
                bool(status["unknown_calls"] or status["unpriced_calls"]),
            )
            if state != previous and any(state[1:]):
                log.warning(
                    "llm.budget_warning",
                    token_warning=state[1],
                    spend_warning=state[2],
                    uncertain=state[3],
                )
            previous = state
        except Exception as exc:  # noqa: BLE001 — reporting must not stop incident processing
            metrics.llm_accounting_failures.inc()
            log.error("llm.budget_snapshot_failed", failure_type=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=15)
