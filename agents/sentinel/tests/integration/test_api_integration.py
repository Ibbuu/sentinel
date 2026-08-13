"""End-to-end API test in "no-LLM mode" (ADR 0006 §Consequences).

Drives the real FastAPI app over HTTP against real Postgres, with the graph
built from fakes (FakeToolCallingModel + fake MCP + InMemorySaver). Proves the
walking skeleton: POST an alert → the run pauses at the approval interrupt →
GET the pending approval → decide → the run resumes → the incident closes.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.app import create_app
from sentinel.api.runtime import IncidentRuntime
from sentinel.api.startup import resume_scan
from sentinel.config import Settings
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import build_incident_graph
from sentinel.graph.deps import WriteNodeDeps
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_full_graph_integration import (
    _model_responses,
    _readonly_tool,
    _write_tool,
)

pytestmark = pytest.mark.integration

_OPERATOR = {"X-Sentinel-Operator": "alice"}
_ALERT = {
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "PodCrash", "namespace": "boutique", "pod": "cart"},
            "annotations": {"summary": "cart is crashlooping"},
        }
    ]
}


_WEBHOOK_TOKEN = "test-webhook-token"
_WEBHOOK_AUTH = {"Authorization": f"Bearer {_WEBHOOK_TOKEN}"}


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://u:p@localhost/sentinel",
        s3_bucket="sentinel-test",
        anthropic_api_key="x",
        alert_webhook_token=_WEBHOOK_TOKEN,
    )  # type: ignore[call-arg]


@asynccontextmanager
async def _app_client(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> AsyncIterator[tuple[httpx.AsyncClient, IncidentRuntime, Any]]:
    @asynccontextmanager
    async def runtime_factory(settings: Settings) -> AsyncIterator[IncidentRuntime]:
        deps = WriteNodeDeps(
            session_factory=session_factory,
            registry=SubscriberRegistry(),
            tenant_id=DEFAULT_TENANT_ID,
            chat_model=model,
            k8s_readonly=make_k8s_client([_readonly_tool("Running")]),
            archiver=fake_archiver,
            k8s_write=make_k8s_client([_write_tool()]),
        )
        graph = build_incident_graph(deps, InMemorySaver())
        runtime = IncidentRuntime(
            graph=graph,
            session_factory=session_factory,
            registry=deps.registry,
            tenant_id=DEFAULT_TENANT_ID,
            identity_labels=["alertname", "namespace", "pod"],
        )
        await resume_scan(session_factory, DEFAULT_TENANT_ID)
        try:
            yield runtime
        finally:
            await runtime.aclose()

    app = create_app(settings=_settings(), runtime_factory=runtime_factory)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers=_OPERATOR
        ) as client:
            yield client, app.state.runtime, app


async def test_full_incident_lifecycle_over_http(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        runtime,
        _app,
    ):
        # Alert in → 202, an incident is created and the run starts.
        resp = await client.post("/v1/alerts/alertmanager", json=_ALERT, headers=_WEBHOOK_AUTH)
        assert resp.status_code == 202
        ingested = resp.json()["ingested"]
        assert len(ingested) == 1 and ingested[0]["deduped"] is False
        incident_id = ingested[0]["incident_id"]

        # Run proceeds to the approval interrupt.
        await runtime.wait_idle()

        pending = (await client.get("/v1/approvals")).json()
        assert len(pending) == 1
        approval = pending[0]
        assert approval["incident_id"] == incident_id
        assert approval["decision"] is None

        # Approve → 202, the run resumes and completes.
        decide = await client.post(
            f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"}
        )
        assert decide.status_code == 202
        await runtime.wait_idle()

        detail = (await client.get(f"/v1/incidents/{incident_id}")).json()
        assert detail["incident"]["status"] == "closed"
        assert detail["remediations"][0]["status"] == "succeeded"
        assert detail["verifications"][0]["outcome"] == "succeeded"

        # The decided approval is no longer pending.
        assert (await client.get("/v1/approvals")).json() == []


async def test_duplicate_alert_is_deduped(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        runtime,
        _app,
    ):
        first = (
            await client.post("/v1/alerts/alertmanager", json=_ALERT, headers=_WEBHOOK_AUTH)
        ).json()["ingested"][0]
        second = (
            await client.post("/v1/alerts/alertmanager", json=_ALERT, headers=_WEBHOOK_AUTH)
        ).json()["ingested"][0]
        assert first["deduped"] is False
        assert second["deduped"] is True
        assert second["incident_id"] == first["incident_id"]
        await runtime.wait_idle()


async def test_auth_gates(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        _runtime,
        app,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as bare:
            # Operator routes: no operator header → 422.
            assert (await bare.get("/v1/approvals")).status_code == 422
            # Machine webhook: no bearer token → 401 (ADR 0008), not 422.
            assert (await bare.post("/v1/alerts/alertmanager", json=_ALERT)).status_code == 401
            # Wrong token → 401.
            wrong = await bare.post(
                "/v1/alerts/alertmanager", json=_ALERT, headers={"Authorization": "Bearer nope"}
            )
            assert wrong.status_code == 401

        # Health endpoints need no auth.
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 200
