"""Authenticated per-replica metrics, including an unready standby."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from sentinel.api.app import create_app
from sentinel.api.runtime import IncidentRuntime
from sentinel.config import Settings
from sentinel.events.registry import SubscriberRegistry
from sentinel.events.relay import RelayStats, run_relay
from sentinel.metrics import RuntimeMetrics


@pytest.mark.asyncio
async def test_metrics_require_token_and_are_available_on_standby() -> None:
    metrics = RuntimeMetrics()
    metrics.graph_run_failures.inc()
    metrics.event_deliveries.labels(outcome="retried").inc(2)
    runtime = SimpleNamespace(serving=False, metrics=metrics)

    @asynccontextmanager
    async def factory(_settings):
        yield runtime

    settings = Settings(
        database_url="postgresql+psycopg://user:pass@localhost/db",
        s3_bucket="test",
        metrics_bearer_token="scrape-secret-which-is-long-enough",
    )
    app = create_app(settings=settings, runtime_factory=factory)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/metrics")).status_code == 401
        assert (
            await client.get("/metrics", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401
        response = await client.get(
            "/metrics", headers={"Authorization": "Bearer scrape-secret-which-is-long-enough"}
        )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "sentinel_leader 0.0" in response.text
    assert "sentinel_graph_run_failures_total 1.0" in response.text
    assert "sentinel_graph_runs_started_total 0.0" in response.text
    assert "sentinel_graph_runs_active 0.0" in response.text
    assert 'sentinel_graph_run_duration_seconds_count{outcome="completed"} 0.0' in response.text
    assert 'sentinel_event_deliveries_total{outcome="retried"} 2.0' in response.text
    assert "scrape-secret-which-is-long-enough" not in response.text


def test_short_metrics_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            s3_bucket="test",
            metrics_bearer_token="short",
        )


@pytest.mark.asyncio
async def test_metrics_disabled_without_token() -> None:
    @asynccontextmanager
    async def factory(_settings):
        yield SimpleNamespace(serving=True, metrics=RuntimeMetrics())

    settings = Settings(database_url="postgresql+psycopg://localhost/db", s3_bucket="test")
    app = create_app(settings=settings, runtime_factory=factory)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/metrics", headers={"Authorization": "Bearer x"})
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_failed_background_run_increments_counter() -> None:
    runtime = IncidentRuntime(
        graph=MagicMock(),
        session_factory=MagicMock(),
        registry=SubscriberRegistry(),
        tenant_id=uuid4(),
        identity_labels=[],
    )
    runtime._mark_failed = AsyncMock()

    async def fail() -> None:
        raise RuntimeError("graph failed")

    await runtime._guard(uuid4(), fail())
    assert runtime.metrics.graph_run_failures._value.get() == 1
    runtime._mark_failed.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled"])
async def test_graph_run_lifecycle_metrics(outcome: str) -> None:
    runtime = IncidentRuntime(
        graph=MagicMock(),
        session_factory=MagicMock(),
        registry=SubscriberRegistry(),
        tenant_id=uuid4(),
        identity_labels=[],
    )
    runtime._mark_failed = AsyncMock()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def run() -> None:
        entered.set()
        await release.wait()
        if outcome == "failed":
            raise RuntimeError("graph failed")

    task = asyncio.create_task(runtime._guard(uuid4(), run()))
    try:
        await entered.wait()
        registry = runtime.metrics.registry
        assert registry.get_sample_value("sentinel_graph_runs_started_total") == 1
        assert registry.get_sample_value("sentinel_graph_runs_active") == 1
        for label in ("completed", "failed", "cancelled"):
            assert (
                registry.get_sample_value(
                    "sentinel_graph_run_duration_seconds_count", {"outcome": label}
                )
                == 0
            )

        if outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            release.set()
            await task

        assert registry.get_sample_value("sentinel_graph_runs_active") == 0
        for label in ("completed", "failed", "cancelled"):
            assert registry.get_sample_value(
                "sentinel_graph_run_duration_seconds_count", {"outcome": label}
            ) == (1 if label == outcome else 0)
        assert registry.get_sample_value("sentinel_graph_run_failures_total") == (
            1 if outcome == "failed" else 0
        )
        assert runtime._mark_failed.await_count == (1 if outcome == "failed" else 0)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_graph_run_active_gauge_tracks_concurrent_runs() -> None:
    runtime = IncidentRuntime(
        graph=MagicMock(),
        session_factory=MagicMock(),
        registry=SubscriberRegistry(),
        tenant_id=uuid4(),
        identity_labels=[],
    )
    entered = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]

    async def run(index: int) -> None:
        entered[index].set()
        await release[index].wait()

    tasks = [asyncio.create_task(runtime._guard(uuid4(), run(i))) for i in range(2)]
    try:
        await asyncio.gather(*(event.wait() for event in entered))
        registry = runtime.metrics.registry
        assert registry.get_sample_value("sentinel_graph_runs_active") == 2
        release[0].set()
        await tasks[0]
        assert registry.get_sample_value("sentinel_graph_runs_active") == 1
        release[1].set()
        await tasks[1]
        assert registry.get_sample_value("sentinel_graph_runs_active") == 0
        assert registry.get_sample_value("sentinel_graph_runs_started_total") == 2
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_fails", [False, True])
async def test_relay_metrics_only_count_committed_outcomes(commit_fails: bool) -> None:
    metrics = RuntimeMetrics()
    stop = asyncio.Event()
    session = AsyncMock()
    transaction = AsyncMock()
    transaction.__aexit__.side_effect = RuntimeError("commit failed") if commit_fails else None
    session.begin = MagicMock(return_value=transaction)
    session_context = AsyncMock()
    session_context.__aenter__.return_value = session
    factory = MagicMock(return_value=session_context)

    async def batch(*args, **kwargs):
        stop.set()
        return RelayStats(delivered=1, retried=2, dead_lettered=3)

    with patch("sentinel.events.relay.relay_once", side_effect=batch):
        await run_relay(factory, SubscriberRegistry(), uuid4(), stop=stop, metrics=metrics)
    assert metrics.event_deliveries.labels(outcome="delivered")._value.get() == (
        0 if commit_fails else 1
    )
    assert metrics.event_deliveries.labels(outcome="retried")._value.get() == (
        0 if commit_fails else 2
    )
    assert metrics.event_deliveries.labels(outcome="dead_lettered")._value.get() == (
        0 if commit_fails else 3
    )
    assert metrics.relay_pass_failures._value.get() == (1 if commit_fails else 0)
