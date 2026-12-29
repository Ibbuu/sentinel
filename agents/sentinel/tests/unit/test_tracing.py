"""Metadata tracing never exports graph input, output, or exception content."""

import asyncio
import json
import threading
from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import requests
from langchain_core.runnables import RunnableLambda
from langsmith import Client, tracing_context
from langsmith.utils import tracing_is_enabled
from requests.adapters import BaseAdapter

from sentinel.api.runtime import IncidentRuntime
from sentinel.config import Settings
from sentinel.events.registry import SubscriberRegistry
from sentinel.metrics import RuntimeMetrics
from sentinel.tracing import MetadataTracer, RunRecord, build_metadata_tracer


@pytest.mark.asyncio
async def test_sdk_exports_only_allowlisted_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)
    monkeypatch.delenv("LANGCHAIN_ENDPOINT", raising=False)
    monkeypatch.setenv("LANGSMITH_RUNS_ENDPOINTS", '{"https://unrelated.invalid":"other-key"}')
    monkeypatch.setenv("LANGSMITH_METADATA_SECRET", "must-not-be-exported")
    calls = []

    def capture(_client, method, pathname, **kwargs):
        calls.append((method, pathname, kwargs))

    monkeypatch.setattr(Client, "request_with_retries", capture)
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        tracing_endpoint="https://customer.invalid",
        tracing_api_key="test-key",
        tracing_project="sentinel",
        tracing_sampling_rate=1,
    )
    tracer = build_metadata_tracer(settings, RuntimeMetrics())
    assert tracer is not None
    try:
        now = datetime.now(UTC)
        tracer.record(RunRecord(start=now, end=now, outcome="failed"))
        await tracer._queue.join()
        assert len(calls) == 1
        method, pathname, kwargs = calls[0]
        assert method == "POST"
        assert pathname == "https://customer.invalid/runs"
        payload = json.loads(kwargs["request_kwargs"]["data"])
        assert set(payload) == {
            "id",
            "name",
            "session_name",
            "run_type",
            "inputs",
            "outputs",
            "start_time",
            "end_time",
        }
        assert payload["inputs"] == {}
        assert payload["outputs"] == {"outcome": "failed"}
        assert "must-not-be-exported" not in json.dumps(payload)
        assert "test-key" not in json.dumps(payload)
        assert tracer._client.session.trust_env is False
        assert tracer._client.session.max_redirects == 0
    finally:
        await tracer.aclose()


@pytest.mark.asyncio
async def test_export_failure_is_reported_without_exception_content(caplog) -> None:
    client = MagicMock(spec=Client)
    client.create_run.side_effect = RuntimeError("sensitive exception text")
    metrics = RuntimeMetrics()
    tracer = MetadataTracer(client, "sentinel", 1, metrics)
    try:
        now = datetime.now(UTC)
        tracer.record(RunRecord(start=now, end=now, outcome="failed"))
        await tracer._queue.join()
        assert metrics.trace_export_failures._value.get() == 1
        assert "tracing.export_failed" in caplog.text
        assert "sensitive exception text" not in caplog.text
    finally:
        await tracer.aclose()


@pytest.mark.asyncio
async def test_sdk_session_does_not_follow_redirects() -> None:
    class RedirectAdapter(BaseAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.urls = []

        def send(self, request, **kwargs):
            self.urls.append(request.url)
            response = requests.Response()
            response.status_code = 302
            response.headers["Location"] = "https://unrelated.invalid/collect"
            response.url = request.url
            response.request = request
            return response

        def close(self) -> None:
            pass

    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        tracing_endpoint="https://customer.invalid",
        tracing_api_key="test-key",
        tracing_project="sentinel",
        tracing_sampling_rate=1,
    )
    tracer = build_metadata_tracer(settings, RuntimeMetrics())
    assert tracer is not None
    adapter = RedirectAdapter()
    tracer._client.session.mount("https://", adapter)
    try:
        with pytest.raises(requests.TooManyRedirects):
            tracer._client.session.get("https://customer.invalid/runs")
        assert adapter.urls == ["https://customer.invalid/runs"]
    finally:
        await tracer.aclose()


@pytest.mark.asyncio
async def test_sampling_and_queue_overflow_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MagicMock(spec=Client)
    entered = threading.Event()
    release = threading.Event()

    def blocked_export(**kwargs) -> None:
        entered.set()
        release.wait(timeout=5)

    client.create_run.side_effect = blocked_export
    metrics = RuntimeMetrics()
    tracer = MetadataTracer(client, "sentinel", 0.5, metrics)
    now = datetime.now(UTC)
    record = RunRecord(start=now, end=now, outcome="completed")
    try:
        monkeypatch.setattr("sentinel.tracing.random.random", lambda: 0.75)
        tracer.record(record)
        assert tracer._queue.empty()
        monkeypatch.setattr("sentinel.tracing.random.random", lambda: 0.25)
        tracer.record(record)
        assert await asyncio.to_thread(entered.wait, 2)
        for _ in range(257):
            tracer.record(record)
        assert tracer._queue.qsize() == 256
        assert metrics.trace_records_dropped._value.get() == 1
    finally:
        release.set()
        await tracer.aclose()


@pytest.mark.asyncio
async def test_graph_disables_ambient_automatic_tracing() -> None:
    runtime = IncidentRuntime(
        graph=MagicMock(),
        session_factory=MagicMock(),
        registry=SubscriberRegistry(),
        tenant_id=uuid4(),
        identity_labels=[],
    )

    async def graph_run() -> None:
        assert tracing_is_enabled() is False

    with tracing_context(enabled=True):
        await runtime._guard(uuid4(), graph_run())
        assert tracing_is_enabled() is True
    assert runtime.metrics.graph_run_failures._value.get() == 0


@pytest.mark.asyncio
async def test_graph_content_does_not_reach_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)
    monkeypatch.delenv("LANGCHAIN_ENDPOINT", raising=False)
    monkeypatch.delenv("LANGSMITH_RUNS_ENDPOINTS", raising=False)
    calls = []

    def capture(_client, method, pathname, **kwargs):
        calls.append((method, pathname, kwargs))

    monkeypatch.setattr(Client, "request_with_retries", capture)
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        tracing_endpoint="https://customer.invalid",
        tracing_api_key="test-key",
        tracing_project="sentinel",
        tracing_sampling_rate=1,
    )
    runtime = IncidentRuntime(
        graph=MagicMock(),
        session_factory=MagicMock(),
        registry=SubscriberRegistry(),
        tenant_id=uuid4(),
        identity_labels=[],
    )
    runtime.tracer = build_metadata_tracer(settings, runtime.metrics)
    assert runtime.tracer is not None
    try:
        graph = RunnableLambda(lambda text: f"secret output: {text}")
        with tracing_context(enabled=True):
            await runtime._guard(uuid4(), graph.ainvoke("secret incident input"))
        await runtime.tracer._queue.join()
        assert len(calls) == 1
        payload = json.loads(calls[0][2]["request_kwargs"]["data"])
        assert payload["inputs"] == {}
        assert payload["outputs"] == {"outcome": "completed"}
        assert "secret incident input" not in json.dumps(payload)
        assert "secret output" not in json.dumps(payload)
    finally:
        await runtime.tracer.aclose()
