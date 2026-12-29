"""Model accounting propagates into direct and nested graph calls."""

import asyncio
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, TypedDict
from uuid import uuid4

import pytest
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import create_react_agent
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.runtime import IncidentRuntime
from sentinel.config import Settings
from sentinel.db.models import LeadershipEpoch, LLMUsage
from sentinel.db.repository import tenant_scoped
from sentinel.events.registry import SubscriberRegistry
from sentinel.ha.token import LeadershipToken
from sentinel.llm_accounting import LLMUsageRecorder
from sentinel.llm_budget import run_budget_monitor
from sentinel.llm_usage import ModelPrices, parse_usage
from sentinel.metrics import RuntimeMetrics
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.conftest import FakeToolCallingModel

pytestmark = pytest.mark.integration


@pytest.fixture
async def leader_session_factory(
    session_factory: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
    return session_factory


class _State(TypedDict):
    complete: bool


async def test_callback_reaches_direct_and_nested_calls(
    leader_session_factory: async_sessionmaker[AsyncSession], make_chat_model, sample_tool
) -> None:
    session_factory = leader_session_factory
    usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    model = make_chat_model(
        [
            AIMessage(content="direct", usage_metadata=usage),
            AIMessage(content="nested", usage_metadata=usage),
        ]
    )
    recorder = LLMUsageRecorder(
        session_factory=session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="model",
        prices=None,
        metrics=RuntimeMetrics(),
    )

    async def direct(state: _State) -> dict[str, bool]:
        await model.ainvoke([HumanMessage(content="direct request")])
        return {"complete": False}

    async def nested(state: _State) -> dict[str, bool]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            agent = create_react_agent(model, [sample_tool])
        await agent.ainvoke(
            {"messages": [HumanMessage(content="nested request")]},
            config={"callbacks": [AsyncCallbackHandler()]},
        )
        return {"complete": True}

    builder = StateGraph(_State)
    builder.add_node("direct", direct)
    builder.add_node("nested", nested)
    builder.add_edge(START, "direct")
    builder.add_edge("direct", "nested")
    builder.add_edge("nested", END)
    graph = builder.compile()
    runtime = IncidentRuntime(
        graph=graph,
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    runtime.llm_recorder = recorder
    result = await graph.ainvoke({"complete": False}, config=runtime._thread_config(uuid4()))
    assert result["complete"]
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
    assert snapshot.completed_calls == snapshot.unpriced_calls == 2
    assert snapshot.input_tokens == 20
    assert snapshot.output_tokens == 4
    assert snapshot.unknown_calls == snapshot.pending_calls == 0


async def test_missing_usage_and_model_errors_are_unknown(
    leader_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    session_factory = leader_session_factory
    recorder = LLMUsageRecorder(
        session_factory=session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="model",
        prices=None,
        metrics=RuntimeMetrics(),
    )
    missing, failed = uuid4(), uuid4()
    await recorder.on_chat_model_start({}, [], run_id=missing)
    await recorder.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=AIMessage(content="private"))]]),
        run_id=missing,
    )
    await recorder.on_chat_model_start({}, [], run_id=failed)
    await recorder.on_llm_error(RuntimeError("private"), run_id=failed)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
    assert snapshot.unknown_calls == 2
    assert snapshot.completed_calls == snapshot.pending_calls == 0


async def test_unknown_or_conflicting_model_metadata_is_never_priced(
    leader_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    prices = ModelPrices(input_per_million=Decimal("1"), output_per_million=Decimal("2"))
    recorder = LLMUsageRecorder(
        session_factory=leader_session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="known",
        prices=prices,
        metrics=RuntimeMetrics(),
    )
    run_ids = [uuid4() for _ in range(4)]
    params = [
        {"model": "known"},
        {"model": "unexpected"},
        {},
        {"model": "known", "model_name": "different"},
    ]
    response = LLMResult(
        generations=[
            [
                ChatGeneration(
                    message=AIMessage(
                        content="ok",
                        usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
                    )
                )
            ]
        ]
    )
    for run_id, invocation_params in zip(run_ids, params, strict=True):
        await recorder.on_chat_model_start(
            {}, [], run_id=run_id, invocation_params=invocation_params
        )
        await recorder.on_llm_end(response, run_id=run_id)
    async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (session, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
        rows = (
            await session.execute(
                select(LLMUsage.run_id, LLMUsage.model, LLMUsage.estimated_cost_usd)
            )
        ).all()
    by_id = {run_id: (model, cost) for run_id, model, cost in rows}
    assert by_id[run_ids[0]] == ("known", Decimal("0.000014"))
    assert by_id[run_ids[1]] == ("unexpected", None)
    assert by_id[run_ids[2]] == ("unknown", None)
    assert by_id[run_ids[3]] == ("unknown", None)
    assert snapshot.completed_calls == 4
    assert snapshot.unpriced_calls == 3


async def test_graph_level_retry_records_each_model_invocation(
    leader_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class RetryModel(FakeToolCallingModel):
        attempts: int = 0

        def _get_invocation_params(self, stop=None, **kwargs):
            return {**super()._get_invocation_params(stop=stop, **kwargs), "model": "retry-model"}

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("transient model error")
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    model = RetryModel(
        responses=[
            AIMessage(
                content="ok",
                usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            )
        ]
    )
    recorder = LLMUsageRecorder(
        session_factory=leader_session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="retry-model",
        prices=ModelPrices(input_per_million=Decimal("3"), output_per_million=Decimal("4")),
        metrics=RuntimeMetrics(),
    )
    await model.with_retry(stop_after_attempt=2, wait_exponential_jitter=False).ainvoke(
        [HumanMessage(content="retry")], config={"callbacks": [recorder]}
    )
    async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (session, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
        rows = (await session.execute(select(LLMUsage.model, LLMUsage.status))).all()
    assert sorted(rows) == [("retry-model", "completed"), ("retry-model", "unknown")]
    assert snapshot.completed_calls == snapshot.unknown_calls == 1
    assert snapshot.estimated_cost_usd == Decimal("0.000038")


async def test_accounting_failure_warns_without_raising(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch, capsys
) -> None:
    @asynccontextmanager
    async def unavailable(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise RuntimeError("sensitive database error")
        yield  # pragma: no cover

    monkeypatch.setattr("sentinel.llm_accounting.fenced_tenant_scoped", unavailable)
    metrics = RuntimeMetrics()
    recorder = LLMUsageRecorder(
        session_factory=session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="model",
        prices=None,
        metrics=metrics,
    )
    await recorder.on_chat_model_start({}, [], run_id=uuid4())
    assert b"sentinel_llm_accounting_failures_total 1.0" in metrics.render(serving=True)
    logs = capsys.readouterr().out
    assert "llm.accounting_failed" in logs
    assert "sensitive database error" not in logs


async def test_stale_callback_cannot_finalize_usage(
    leader_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    metrics = RuntimeMetrics()
    recorder = LLMUsageRecorder(
        session_factory=leader_session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        epoch=1,
        provider="test",
        model="model",
        prices=None,
        metrics=metrics,
    )
    run_id = uuid4()
    await recorder.on_chat_model_start({}, [], run_id=run_id)
    async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (session, _):
        await session.execute(
            update(LeadershipEpoch)
            .where(LeadershipEpoch.tenant_id == DEFAULT_TENANT_ID)
            .values(epoch=2)
        )
    await recorder.on_llm_error(RuntimeError("failed"), run_id=run_id)
    async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (_, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
    assert snapshot.pending_calls == 1
    assert snapshot.unknown_calls == 0
    assert b"sentinel_llm_accounting_failures_total 1.0" in metrics.render(serving=True)


async def test_budget_monitor_recovers_old_calls_and_updates_metrics(
    leader_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    usage = parse_usage({"input_tokens": 80, "output_tokens": 0, "total_tokens": 80})
    assert usage is not None
    async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (session, repo):
        await repo.start_llm_usage(
            run_id=uuid4(), epoch=1, provider="test", model="model", prices=None
        )
        current = uuid4()
        await repo.start_llm_usage(
            run_id=current, epoch=2, provider="test", model="model", prices=None
        )
        await repo.complete_llm_usage(current, usage)
        await session.execute(
            update(LeadershipEpoch)
            .where(LeadershipEpoch.tenant_id == DEFAULT_TENANT_ID)
            .values(epoch=2)
        )
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        llm_budget_enabled=True,
        llm_monthly_token_limit=100,
        llm_monthly_usd_limit="10",
        llm_warning_fraction="0.8",
        llm_input_price="1",
        llm_output_price="2",
    )
    metrics = RuntimeMetrics()
    stop = asyncio.Event()
    task = asyncio.create_task(
        run_budget_monitor(
            leader_session_factory,
            LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=2),
            settings,
            metrics,
            stop,
        )
    )
    try:
        async with asyncio.timeout(5):
            while b'sentinel_llm_budget_warning{kind="tokens"} 1.0' not in metrics.render(
                serving=True
            ):
                await asyncio.sleep(0.01)
        output = metrics.render(serving=True)
        assert b"sentinel_llm_usage_uncertain_calls 2.0" in output
        async with tenant_scoped(leader_session_factory, DEFAULT_TENANT_ID) as (_, repo):
            snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
        assert snapshot.unknown_calls == 1
        assert snapshot.unpriced_calls == 1
    finally:
        stop.set()
        await task
