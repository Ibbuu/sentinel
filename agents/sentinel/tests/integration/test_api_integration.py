"""End-to-end API test in "no-LLM mode" (ADR 0006 §Consequences).

Drives the real FastAPI app over HTTP against real Postgres, with the graph
built from fakes (FakeToolCallingModel + fake MCP + InMemorySaver). Proves the
walking skeleton: POST an alert → the run pauses at the approval interrupt →
GET the pending approval → decide → the run resumes → the incident closes.
"""

import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.app import create_app
from sentinel.api.auth import OidcValidator, Role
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
        group_roles={"sentinel-viewers": Role.viewer, "sentinel-ops": Role.operator},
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
