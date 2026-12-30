"""Local production-lifecycle leadership and admission checks."""

import asyncio
import multiprocessing
import sys
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.api.app import create_app
from sentinel.config import Settings
from sentinel.db.engine import create_session_factory
from sentinel.db.models import LeadershipEpoch, LLMRatePermit, LLMUsage
from sentinel.db.repository import tenant_scoped
from sentinel.ha.fencing import StaleLeadership
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.conftest import FakeToolCallingModel
from sentinel.tests.integration.test_api_integration import (
    _ALERT,
    _WEBHOOK_AUTH,
    _WEBHOOK_TOKEN,
    _bearer,
    _test_validator,
)
from sentinel.tests.integration.test_full_graph_integration import (
    _model_responses,
    _readonly_tool,
)

pytestmark = pytest.mark.integration


class NamedFakeModel(FakeToolCallingModel):
    model_id: str

    def _get_invocation_params(self, stop=None, **kwargs):
        return {**super()._get_invocation_params(stop=stop, **kwargs), "model": self.model_id}


async def _wait_until(predicate, timeout: float = 20) -> None:
    async def wait() -> None:
        while not predicate():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(wait(), timeout)


def _process_runtime(postgres_url: str, connection) -> None:
    async def serve() -> None:
        settings = Settings(database_url=postgres_url, s3_bucket="test")  # type: ignore[call-arg]
        with patch(
            "sentinel.llm.build_chat_model", return_value=FakeToolCallingModel(responses=[])
        ):
            app = create_app(settings=settings)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                while True:
                    if connection.poll():
                        command = connection.recv()
                        if command == "stop":
                            return
                        if command == "state":
                            response = await client.get("/v1/me")
                            connection.send((app.state.runtime.serving, response.status_code))
                    await asyncio.sleep(0.05)

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(serve())


async def _process_state(connection) -> tuple[bool, int]:
    connection.send("state")
    await _wait_until(connection.poll)
    return connection.recv()


async def test_separate_process_failover_pauses_writes(
    postgres_url: str, migrated_async_engine: AsyncEngine
) -> None:
    from sentinel.db.engine import create_session_factory

    context = multiprocessing.get_context("spawn")
    parents = []
    processes = []
    try:
        for _ in range(2):
            parent, child = context.Pipe()
            process = context.Process(target=_process_runtime, args=(postgres_url, child))
            process.start()
            child.close()
            parents.append(parent)
            processes.append(process)
        for _ in range(100):
            states = [await _process_state(connection) for connection in parents]
            assert all(p.is_alive() for p in processes)
            if sum(state[0] for state in states) == 1:
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("no single leader elected")
        old = next(i for i, state in enumerate(states) if state[0])
        standby = 1 - old
        assert states[standby] == (False, 503)
        sf = create_session_factory(migrated_async_engine)
        async with tenant_scoped(sf, DEFAULT_TENANT_ID) as (_, repo):
            gate = await repo.read_write_gate()
            assert gate is not None and gate.paused
            await repo.unpause_writes(actor="admin", reason="previous executor checked")
        processes[old].terminate()
        await asyncio.to_thread(processes[old].join, 10)
        assert not processes[old].is_alive()
        for _ in range(100):
            if (await _process_state(parents[standby]))[0]:
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("standby did not take over")
        async with tenant_scoped(sf, DEFAULT_TENANT_ID) as (_, repo):
            gate = await repo.read_write_gate()
            assert gate is not None and gate.paused and gate.changed_by == "leadership"
    finally:
        for process, connection in zip(processes, parents, strict=True):
            if process.is_alive():
                connection.send("stop")
                await asyncio.to_thread(process.join, 10)
            if process.is_alive():
                process.terminate()
                await asyncio.to_thread(process.join, 10)
            connection.close()


async def test_runtime_takeover_pauses_and_fences_old_transactions(
    postgres_url: str,
    migrated_async_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    make_chat_model,
) -> None:
    monkeypatch.setattr("sentinel.llm.build_chat_model", lambda settings: make_chat_model([]))
    settings = Settings(database_url=postgres_url, s3_bucket="test")  # type: ignore[call-arg]
    first, second = create_app(settings=settings), create_app(settings=settings)
    first.state.oidc_validator = _test_validator()
    second.state.oidc_validator = _test_validator()
    entered, cancelled = asyncio.Event(), asyncio.Event()
    graph_entered, graph_cancelled = asyncio.Event(), asyncio.Event()

    async def held_request() -> dict[str, bool]:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return {"finished": True}

    async def held_graph() -> None:
        graph_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            graph_cancelled.set()

    first.add_api_route("/v1/test-held", held_request)
    second.add_api_route("/v1/test-held", held_request)
    async with (
        first.router.lifespan_context(first),
        second.router.lifespan_context(second),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://test") as a,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://test") as b,
    ):
        await _wait_until(lambda: first.state.runtime.serving != second.state.runtime.serving)
        leader, leader_client, standby = (
            (first, a, b) if first.state.runtime.serving else (second, b, a)
        )
        assert (await leader_client.get("/readyz")).status_code == 200
        assert (await standby.get("/healthz")).status_code == 200
        assert (await standby.get("/readyz")).status_code == 503
        assert (await standby.get("/v1/me")).status_code == 503
        assert (await standby.post("/v1/alerts/alertmanager", json={})).status_code == 503
        old_factory = leader.state.runtime.session_factory
        async with tenant_scoped(old_factory, DEFAULT_TENANT_ID) as (_, repo):
            gate = await repo.read_write_gate()
            assert gate is not None and gate.paused
            await repo.unpause_writes(actor="admin", reason="previous executor checked")
        request = asyncio.create_task(leader_client.get("/v1/test-held"))
        leader.state.runtime._spawn(uuid4(), held_graph())
        await asyncio.wait_for(entered.wait(), 10)
        await asyncio.wait_for(graph_entered.wait(), 10)
        async with await psycopg.AsyncConnection.connect(
            postgres_url.replace("+psycopg", ""), autocommit=True
        ) as admin:
            cursor = await admin.execute(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted"
            )
            rows = await cursor.fetchall()
            assert len(rows) == 1
            await admin.execute("SELECT pg_terminate_backend(%s)", (rows[0][0],))
        await _wait_until(lambda: not leader.state.runtime.serving)
        await asyncio.wait_for(cancelled.wait(), 10)
        await asyncio.wait_for(graph_cancelled.wait(), 10)
        await asyncio.gather(request, return_exceptions=True)
        await _wait_until(lambda: first.state.runtime.serving != second.state.runtime.serving)
        new_leader = first if first.state.runtime.serving else second
        async with tenant_scoped(new_leader.state.runtime.session_factory, DEFAULT_TENANT_ID) as (
            _,
            repo,
        ):
            gate = await repo.read_write_gate()
            assert gate is not None and gate.paused and gate.changed_by == "leadership"
        with pytest.raises(StaleLeadership):
            async with tenant_scoped(old_factory, DEFAULT_TENANT_ID) as (_, repo):
                await repo.unpause_writes(actor="stale", reason="must fail")


async def test_active_runtime_rejects_mismatched_deployment_identity(
    postgres_url: str,
    migrated_async_engine: AsyncEngine,
) -> None:
    settings = Settings(
        database_url=postgres_url,
        s3_bucket="test",
        tenant_name="different-deployment",
    )  # type: ignore[call-arg]
    app = create_app(settings=settings)
    with pytest.raises(RuntimeError, match="tenant identity"):
        async with app.router.lifespan_context(app):
            pytest.fail("mismatched tenant must not start")


@pytest.mark.parametrize("accounting_enabled", [False, True])
async def test_active_runtime_recommends_with_fenced_checkpoints(
    postgres_url: str,
    migrated_async_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    make_chat_model,
    make_k8s_client,
    fake_archiver,
    accounting_enabled: bool,
) -> None:
    responses = _model_responses()
    if accounting_enabled:
        for message in responses:
            message.usage_metadata = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    if accounting_enabled:
        models = {
            "claude-sonnet-4-5": NamedFakeModel(
                model_id="claude-sonnet-4-5", responses=responses[:1]
            ),
            "kube-model": NamedFakeModel(model_id="kube-model", responses=responses[1:3]),
            "risk-model": NamedFakeModel(model_id="risk-model", responses=responses[3:4]),
            "critic-model": NamedFakeModel(model_id="critic-model", responses=responses[4:5]),
            "rca-model": NamedFakeModel(model_id="rca-model", responses=responses[5:]),
        }
        monkeypatch.setattr(
            "sentinel.llm.build_chat_model",
            lambda settings, model_name=None: models[model_name or settings.anthropic_model],
        )
    else:
        model = make_chat_model(responses)
        monkeypatch.setattr("sentinel.llm.build_chat_model", lambda settings: model)

    def readonly_client(_url, name):
        assert name == "k8s-mcp-readonly", "runtime must not construct a write MCP client"
        return make_k8s_client([_readonly_tool("Running")])

    monkeypatch.setattr("sentinel.mcp.kubernetes.KubernetesMCPClient", readonly_client)
    monkeypatch.setattr(
        "sentinel.events.retention.S3Archiver", lambda *args, **kwargs: fake_archiver
    )
    budget = (
        {
            "llm_budget_enabled": True,
            "llm_monthly_token_limit": 1,
            "llm_monthly_usd_limit": "10",
            "llm_warning_fraction": "0.8",
            "llm_input_price": "1",
            "llm_output_price": "2",
            "llm_node_models": {
                "kubernetes": "kube-model",
                "risk": "risk-model",
                "critic": "critic-model",
                "rca": "rca-model",
            },
            "llm_model_prices": {
                "kube-model": {"input_per_million": "3", "output_per_million": "4"},
                "risk-model": {"input_per_million": "5", "output_per_million": "6"},
                "critic-model": {"input_per_million": "9", "output_per_million": "10"},
                "rca-model": {"input_per_million": "7", "output_per_million": "8"},
            },
            "llm_rate_limit_enabled": True,
            "llm_requests_per_minute": 100,
            "llm_max_concurrent": 3,
            "llm_rate_wait_seconds": 5,
        }
        if accounting_enabled
        else {}
    )
    settings = Settings(
        database_url=postgres_url, s3_bucket="test", alert_webhook_token=_WEBHOOK_TOKEN, **budget
    )  # type: ignore[call-arg]
    app = create_app(settings=settings)
    app.state.oidc_validator = _test_validator()
    admin = _bearer(groups=["sentinel-admins"])
    operator = _bearer(groups=["sentinel-ops"])
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _wait_until(lambda: app.state.runtime.serving)
        assert (
            await client.post(
                "/v1/write-gate/unpause",
                headers=admin,
                json={"justification": "previous executor and requests reconciled"},
            )
        ).status_code == 200
        response = await client.post("/v1/alerts/alertmanager", headers=_WEBHOOK_AUTH, json=_ALERT)
        assert response.status_code == 202
        incident_id = response.json()["ingested"][0]["incident_id"]
        await asyncio.wait_for(app.state.runtime.wait_idle(), timeout=20)
        approvals = (await client.get("/v1/approvals", headers=operator)).json()
        assert approvals == []
        incident = (await client.get(f"/v1/incidents/{incident_id}", headers=operator)).json()
        assert incident["incident"]["status"] == "escalated"
        assert incident["remediations"] == []
        usage = await client.get("/v1/llm-usage", headers=operator)
        if accounting_enabled:
            assert usage.status_code == 200
            assert usage.json()["completed_calls"] == 6
            assert usage.json()["unpriced_calls"] == 0
            assert Decimal(usage.json()["estimated_cost_usd"]) == Decimal("0.000348")
            assert usage.json()["pending_calls"] == 0
            assert usage.json()["token_warning"] is True
            async with tenant_scoped(app.state.runtime.session_factory, DEFAULT_TENANT_ID) as (
                session,
                _,
            ):
                permits = await session.scalar(
                    select(func.count())
                    .select_from(LLMRatePermit)
                    .where(
                        LLMRatePermit.tenant_id == DEFAULT_TENANT_ID,
                        LLMRatePermit.released_at.is_not(None),
                    )
                )
                rows = (
                    await session.execute(select(LLMUsage.model, LLMUsage.estimated_cost_usd))
                ).all()
            assert permits == 6
            assert sorted(rows) == sorted(
                [
                    ("claude-sonnet-4-5", Decimal("0.000014")),
                    ("kube-model", Decimal("0.000038")),
                    ("kube-model", Decimal("0.000038")),
                    ("risk-model", Decimal("0.000062")),
                    ("critic-model", Decimal("0.000110")),
                    ("rca-model", Decimal("0.000086")),
                ]
            )
        else:
            assert usage.status_code == 404


async def test_leader_activation_recovers_interrupted_model_calls(
    postgres_url: str,
    migrated_async_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    make_chat_model,
) -> None:
    factory = create_session_factory(migrated_async_engine)
    async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
        await repo.start_llm_usage(
            run_id=uuid4(), epoch=1, provider="test", model="model", prices=None
        )
    monkeypatch.setattr("sentinel.llm.build_chat_model", lambda settings: make_chat_model([]))
    settings = Settings(
        database_url=postgres_url,
        s3_bucket="test",
        llm_budget_enabled=True,
        llm_monthly_token_limit=100,
        llm_monthly_usd_limit="10",
        llm_warning_fraction="0.8",
        llm_input_price="1",
        llm_output_price="2",
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        await _wait_until(lambda: app.state.runtime.serving)
        async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (_, repo):
            snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
        assert snapshot.pending_calls == 0
        assert snapshot.unknown_calls == 1


async def test_failed_acquisition_pause_never_enables_admission(
    postgres_url: str,
    migrated_async_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    make_chat_model,
) -> None:
    attempted = asyncio.Event()

    async def fail_pause(*args, **kwargs) -> None:
        attempted.set()
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr("sentinel.llm.build_chat_model", lambda settings: make_chat_model([]))
    monkeypatch.setattr("sentinel.ha.activation.pause_for_acquisition", fail_pause)
    settings = Settings(database_url=postgres_url, s3_bucket="test")  # type: ignore[call-arg]
    app = create_app(settings=settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await asyncio.wait_for(attempted.wait(), 10)
        assert not app.state.runtime.serving
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 503
        assert (await client.get("/v1/me")).status_code == 503
