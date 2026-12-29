"""Shared, fenced admission around actual model invocations."""

import asyncio
import contextlib
from uuid import UUID, uuid4

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable, RunnableConfig
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as SQLTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.ha.fencing import StaleLeadership, fenced_tenant_scoped
from sentinel.ha.token import LeadershipToken
from sentinel.log import get_logger
from sentinel.metrics import RuntimeMetrics

log = get_logger(__name__)
_LEASE_SECONDS = 60
_HEARTBEAT_SECONDS = 20
_DB_TIMEOUT_SECONDS = 2
_RETRY_SECONDS = 0.25


class LLMRateLimitTimeout(RuntimeError):
    """The configured maximum wait for model admission elapsed."""


class LLMRateLimiter:
    def __init__(
        self,
        *,
        factory: async_sessionmaker[AsyncSession],
        token: LeadershipToken,
        max_per_minute: int,
        max_concurrent: int,
        wait_seconds: float,
        metrics: RuntimeMetrics,
    ) -> None:
        self._factory = factory
        self._token = token
        self._max_per_minute = max_per_minute
        self._max_concurrent = max_concurrent
        self._wait_seconds = wait_seconds
        self._metrics = metrics

    def _failure(self, operation: str, exc: BaseException) -> None:
        self._metrics.llm_rate_state_failures.inc()
        log.error(
            "llm.rate_state_unavailable", operation=operation, failure_type=type(exc).__name__
        )

    async def _acquire(self, run_id: UUID) -> bool:
        deadline = asyncio.get_running_loop().time() + self._wait_seconds
        saturated = False
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                self._metrics.llm_rate_timeouts.inc()
                raise LLMRateLimitTimeout("model admission timed out")
            try:
                async with asyncio.timeout(min(_DB_TIMEOUT_SECONDS, remaining)):
                    async with fenced_tenant_scoped(self._factory, self._token) as (_, repo):
                        admitted = await repo.acquire_llm_permit(
                            run_id=run_id,
                            max_per_minute=self._max_per_minute,
                            max_concurrent=self._max_concurrent,
                            lease_seconds=_LEASE_SECONDS,
                        )
            except StaleLeadership:
                raise
            except TimeoutError as exc:
                if saturated and asyncio.get_running_loop().time() >= deadline:
                    self._metrics.llm_rate_timeouts.inc()
                    raise LLMRateLimitTimeout("model admission timed out") from exc
                self._failure("acquire", exc)
                return False
            except (DBAPIError, SQLTimeoutError, OSError) as exc:
                self._failure("acquire", exc)
                return False
            if admitted:
                return True
            saturated = True
            await asyncio.sleep(
                min(_RETRY_SECONDS, max(0, deadline - asyncio.get_running_loop().time()))
            )

    async def _heartbeat(self, run_id: UUID) -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            try:
                async with asyncio.timeout(_DB_TIMEOUT_SECONDS):
                    async with fenced_tenant_scoped(self._factory, self._token) as (_, repo):
                        renewed = await repo.renew_llm_permit(run_id, lease_seconds=_LEASE_SECONDS)
                if not renewed:
                    self._metrics.llm_rate_state_failures.inc()
                    log.error("llm.rate_permit_expired")
                    return
            except StaleLeadership:
                return
            except (DBAPIError, SQLTimeoutError, OSError, TimeoutError) as exc:
                self._failure("renew", exc)

    async def invoke(
        self,
        model: Runnable[LanguageModelInput, BaseMessage],
        messages: LanguageModelInput,
        config: RunnableConfig | None = None,
    ) -> BaseMessage:
        run_id = uuid4()
        admitted = await self._acquire(run_id)
        heartbeat = asyncio.create_task(self._heartbeat(run_id)) if admitted else None
        try:
            return await model.ainvoke(messages, config=config)
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat
                try:
                    async with asyncio.timeout(_DB_TIMEOUT_SECONDS):
                        async with fenced_tenant_scoped(self._factory, self._token) as (_, repo):
                            await repo.release_llm_permit(run_id)
                except StaleLeadership:
                    pass
                except (DBAPIError, SQLTimeoutError, OSError, TimeoutError) as exc:
                    self._failure("release", exc)
