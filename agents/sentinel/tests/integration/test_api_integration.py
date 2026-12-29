"""End-to-end API test in "no-LLM mode" (ADR 0006 §Consequences).

Drives the real FastAPI app over HTTP against real Postgres, with the graph
built from fakes (FakeToolCallingModel + fake MCP + InMemorySaver). Proves the
walking skeleton: POST an alert → the run pauses at the approval interrupt →
GET the pending approval → decide → the run resumes → the incident closes.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.app import create_app
from sentinel.api.auth import OidcValidator, Role
from sentinel.api.runtime import IncidentRuntime
from sentinel.api.startup import resume_scan
from sentinel.config import Settings
from sentinel.db.models import Event
from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType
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

# A real OIDC validator with an injected test JWKS, and helpers to mint real
# signed bearer tokens — so the API's actual auth path (ADR 0017) is exercised,
# not stubbed. The signing key is the injected key set, so validation succeeds
# offline with no IdP.
_ISS = "https://issuer.test"
_AUD = "sentinel"
_SIGNING_KEY = RSAKey.generate_key(2048, parameters={"kid": "test-key"})


def _test_validator() -> OidcValidator:
    return OidcValidator(
        issuer=_ISS,
        audience=_AUD,
        groups_claim="groups",
        group_roles={
            "sentinel-viewers": Role.viewer,
            "sentinel-ops": Role.operator,
            "sentinel-admins": Role.admin,
        },
        key_set=KeySet([_SIGNING_KEY]),
    )


def _bearer(*, groups: list[str], email: str = "alice@sentinel.test") -> dict[str, str]:
    token = jwt.encode(
        {"alg": "RS256", "kid": _SIGNING_KEY.kid},
        {
            "iss": _ISS,
            "aud": _AUD,
            "sub": "u-alice",
            "email": email,
            "groups": groups,
            "exp": int(time.time()) + 300,
        },
        _SIGNING_KEY,
    )
    return {"Authorization": f"Bearer {token}"}


_OPERATOR = _bearer(groups=["sentinel-ops"])  # the default authenticated client acts as operator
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
    # _settings() configures no issuer, so create_app leaves the validator None;
    # inject a real one backed by the test JWKS so the auth path runs for real.
    app.state.oidc_validator = _test_validator()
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

        # New incidents finish with a recommendation and no write approval.
        await runtime.wait_idle()
        detail = (await client.get(f"/v1/incidents/{incident_id}")).json()
        assert detail["incident"]["status"] == "escalated"
        assert detail["remediations"] == []
        assert detail["verifications"] == []
        assert (await client.get("/v1/approvals")).json() == []


async def test_llm_usage_requires_viewer_and_reports_observed_estimates(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    async with _app_client(
        session_factory, make_chat_model([]), make_k8s_client, fake_archiver
    ) as (client, _runtime, app):
        assert (await client.get("/v1/llm-usage")).status_code == 404
        app.state.settings = Settings(
            database_url="postgresql+psycopg://localhost/db",
            s3_bucket="test",
            llm_budget_enabled=True,
            llm_monthly_token_limit=100,
            llm_monthly_usd_limit="10",
            llm_warning_fraction="0.8",
            llm_input_price="1",
            llm_output_price="2",
        )
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
            await repo.start_llm_usage(
                run_id=uuid4(), epoch=1, provider="test", model="model", prices=None
            )
        assert (await client.get("/v1/llm-usage", headers={"Authorization": ""})).status_code == 401
        assert (
            await client.get("/v1/llm-usage", headers=_bearer(groups=["unrecognized"]))
        ).status_code == 403
        response = await client.get("/v1/llm-usage", headers=_bearer(groups=["sentinel-viewers"]))
        assert response.status_code == 200
        body = response.json()
        assert body["pending_calls"] == 1
        assert body["accounting_may_be_incomplete"] is True
        assert body["token_warning"] is False
        assert body["estimated_cost_usd"] == "0"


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


async def test_concurrent_api_decisions_cannot_both_resume(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
    legacy_pending_approval_graph: None,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        runtime,
        _app,
    ):
        response = await client.post("/v1/alerts/alertmanager", json=_ALERT, headers=_WEBHOOK_AUTH)
        incident_id = response.json()["ingested"][0]["incident_id"]
        await runtime.wait_idle()
        approval_id = (await client.get("/v1/approvals")).json()[0]["id"]
        path = f"/v1/approvals/{approval_id}/decide"
        responses = await asyncio.gather(
            client.post(path, json={"decision": "approved"}),
            client.post(path, json={"decision": "approved"}),
        )
        assert sorted(response.status_code for response in responses) == [202, 409]
        await runtime.wait_idle()
        detail = (await client.get(f"/v1/incidents/{incident_id}")).json()
        assert detail["remediations"] == []
        assert detail["incident"]["status"] == "escalated"


async def test_resume_review_requires_admin_and_records_confirmation(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
    legacy_pending_approval_graph: None,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        runtime,
        _app,
    ):
        await client.post("/v1/alerts/alertmanager", json=_ALERT, headers=_WEBHOOK_AUTH)
        await runtime.wait_idle()
        approval_id = (await client.get("/v1/approvals")).json()[0]["id"]
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            incident_id = await repo.submit_approval_decision(
                UUID(approval_id), decision="approved", decided_by="operator", notes=None
            )
            assert incident_id is not None
        await resume_scan(session_factory, DEFAULT_TENANT_ID)
        detail = (await client.get(f"/v1/approvals/{approval_id}")).json()["approval"]
        assert detail["resume_dispatch"] == "review"
        assert detail["decision_request"]["decided_by"] == "operator"
        assert detail["decision_submitted_at"] is not None
        path = f"/v1/approvals/{approval_id}/resume"
        body = {"justification": "Old executor stopped; in-flight requests reconciled"}
        assert (await client.post(path, json=body)).status_code == 403
        admin = _bearer(groups=["sentinel-admins"], email="admin@sentinel.test")
        assert (
            await client.post(path, json={"justification": " "}, headers=admin)
        ).status_code == 422
        assert (await client.post(path, json=body, headers=admin)).status_code == 202
        await runtime.wait_idle()
        detail = (await client.get(f"/v1/approvals/{approval_id}")).json()["approval"]
        assert detail["resume_dispatch"] == "claimed"
        assert detail["resume_confirmed_by"] == "admin@sentinel.test"
        assert detail["resume_confirmation"] == body["justification"]
        assert detail["decision"] == "approved"
        assert (await client.post(path, json=body, headers=admin)).status_code == 409


async def test_write_gate_admin_controls_and_reconciliation(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    model = make_chat_model(_model_responses())
    async with _app_client(session_factory, model, make_k8s_client, fake_archiver) as (
        client,
        _runtime,
        _app,
    ):
        admin = _bearer(groups=["sentinel-admins"], email="admin@sentinel.test")
        viewer = _bearer(groups=["sentinel-viewers"])
        justification = {"justification": "previous executor stopped and examined"}
        assert (await client.get("/v1/write-gate")).json()["paused"] is False
        assert (await client.get("/v1/write-gate", headers=viewer)).status_code == 200
        assert (
            await client.post("/v1/write-gate/pause", json=justification, headers=viewer)
        ).status_code == 403
        assert (await client.post("/v1/write-gate/pause", json=justification)).status_code == 403
        assert (
            await client.post("/v1/write-gate/pause", json={"justification": " "}, headers=admin)
        ).status_code == 422
        assert (
            await client.post("/v1/write-gate/pause", json={}, headers=admin)
        ).status_code == 422
        assert (
            await client.post("/v1/write-gate/pause", json=justification, headers=admin)
        ).status_code == 200
        assert (await client.get("/v1/write-gate")).json()["paused"] is True
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            incident = await repo.add_incident(
                correlation_id=uuid4(), status="open", alert_source="manual", alert_payload={}
            )
            approval = await repo.add_approval(
                incident_id=incident.id,
                proposed_action={},
                reason="test",
                expected_impact="test",
                risk_score=0.1,
                rollback_plan="test",
                verification={},
            )
            row = await repo.add_remediation(
                incident_id=incident.id,
                approval_id=approval.id,
                action_type="restart",
                action_input={},
                action_output={"error": "timeout"},
                status="unknown",
            )
            remediation_id = row.id
        assert (await client.get("/v1/write-gate")).json()["unresolved"][0]["id"] == str(
            remediation_id
        )
        assert (
            await client.post("/v1/write-gate/unpause", json=justification, headers=admin)
        ).status_code == 409
        path = f"/v1/write-gate/remediations/{remediation_id}/reconcile"
        assert (await client.post(path, json=justification)).status_code == 403
        assert (await client.post(path, json=justification, headers=admin)).status_code == 200
        assert (await client.post(path, json=justification, headers=admin)).status_code == 409
        assert (
            await client.post("/v1/write-gate/unpause", json=justification, headers=admin)
        ).status_code == 200
        assert (await client.get("/v1/write-gate")).json()["paused"] is False
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _repo):
            events = (
                (
                    await session.execute(
                        select(Event).where(
                            Event.event_type.in_(
                                [
                                    EventType.WRITE_GATE_CHANGED.value,
                                    EventType.REMEDIATION_RECONCILED.value,
                                ]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert [event.event_type for event in events].count(EventType.WRITE_GATE_CHANGED) == 2
            assert [event.event_type for event in events].count(
                EventType.REMEDIATION_RECONCILED
            ) == 1
            assert all(event.event_metadata["actor"] == "admin@sentinel.test" for event in events)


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
            assert (await bare.get("/v1/me")).status_code == 401
            # Operator routes: no bearer token → 401 (OIDC, ADR 0017).
            assert (await bare.get("/v1/approvals")).status_code == 401
            # An invalid/garbage bearer token → 401.
            assert (
                await bare.get("/v1/approvals", headers={"Authorization": "Bearer nope"})
            ).status_code == 401
            # Machine webhook: no bearer token → 401 (ADR 0008).
            assert (await bare.post("/v1/alerts/alertmanager", json=_ALERT)).status_code == 401
            wrong = await bare.post(
                "/v1/alerts/alertmanager", json=_ALERT, headers={"Authorization": "Bearer nope"}
            )
            assert wrong.status_code == 401

        # RBAC: a viewer can read but not perform an operator action (→ 403).
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=_bearer(groups=["sentinel-viewers"]),
        ) as viewer:
            assert (await viewer.get("/v1/approvals")).status_code == 200
            assert (await viewer.get("/v1/me")).json() == {
                "subject": "u-alice",
                "role": "viewer",
            }
            forbidden = await viewer.post(
                f"/v1/approvals/{uuid4()}/decide", json={"decision": "approved"}
            )
            assert forbidden.status_code == 403

        no_role = await client.get("/v1/me", headers=_bearer(groups=["unmapped"]))
        assert no_role.status_code == 403
        assert (await client.get("/v1/me")).json()["role"] == "operator"

        # Health endpoints need no auth.
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 200
