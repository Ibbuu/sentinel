"""Best-effort accounting callbacks for model invocations."""

import asyncio
from collections.abc import Awaitable
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.ha.fencing import fenced_tenant_scoped
from sentinel.ha.token import LeadershipToken
from sentinel.llm_usage import ModelPrices, parse_usage
from sentinel.log import get_logger
from sentinel.metrics import RuntimeMetrics

log = get_logger(__name__)


class LLMUsageRecorder(AsyncCallbackHandler):
    """Record metadata only; accounting failures must not stop model calls."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        tenant_id: UUID,
        epoch: int,
        provider: str,
        model: str,
        prices: ModelPrices | None,
        metrics: RuntimeMetrics,
        prices_by_model: dict[str, ModelPrices] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._epoch = epoch
        self._token = LeadershipToken(tenant_id=tenant_id, epoch=epoch)
        self._provider = provider
        self._prices_by_model = dict(prices_by_model or {})
        if model not in self._prices_by_model and prices is not None:
            self._prices_by_model[model] = prices
        self._metrics = metrics

    async def _attempt(self, operation: str, work: Awaitable[None]) -> None:
        try:
            await asyncio.wait_for(work, timeout=2)
        except Exception as exc:  # noqa: BLE001 — explicitly warn without interrupting the model
            self._metrics.llm_accounting_failures.inc()
            log.error("llm.accounting_failed", operation=operation, failure_type=type(exc).__name__)

    async def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[list[Any]], *, run_id: UUID, **kwargs: Any
    ) -> None:
        params = kwargs.get("invocation_params")
        model = None
        if isinstance(params, dict):
            names = [
                params.get(key) for key in ("model", "model_name") if params.get(key) is not None
            ]
            if names and all(isinstance(name, str) and name == names[0] and name for name in names):
                model = names[0]
        prices = self._prices_by_model.get(model) if model is not None else None
        if model is None or prices is None:
            log.warning("llm.accounting_unpriced_model", reason="unknown_or_unconfigured")

        async def start() -> None:
            async with fenced_tenant_scoped(self._session_factory, self._token) as (_, repo):
                await repo.start_llm_usage(
                    run_id=run_id,
                    epoch=self._epoch,
                    provider=self._provider,
                    model=model or "unknown",
                    prices=prices,
                )

        await self._attempt("start", start())

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        generation = (
            response.generations[0][0]
            if len(response.generations) == 1 and len(response.generations[0]) == 1
            else None
        )
        metadata = (
            generation.message.usage_metadata
            if isinstance(generation, ChatGeneration) and isinstance(generation.message, AIMessage)
            else None
        )
        usage = parse_usage(dict(metadata) if metadata is not None else None)

        async def finish() -> None:
            async with fenced_tenant_scoped(self._session_factory, self._token) as (_, repo):
                if usage is None:
                    await repo.mark_llm_usage_unknown(run_id, "missing_usage")
                else:
                    await repo.complete_llm_usage(run_id, usage)

        await self._attempt("finish", finish())

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        async def fail() -> None:
            async with fenced_tenant_scoped(self._session_factory, self._token) as (_, repo):
                await repo.mark_llm_usage_unknown(run_id, "model_error")

        await self._attempt("error", fail())
