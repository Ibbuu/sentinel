"""Single-process incident-start recovery against real Postgres."""

import asyncio
from collections.abc import Callable, Sequence
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.runtime import IncidentRuntime
from sentinel.api.startup import resume_scan
from sentinel.db.models import Event, Incident
from sentinel.db.repository import tenant_scoped
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import build_incident_graph
from sentinel.graph.deps import WriteNodeDeps
from sentinel.ingesters.manual import ManualIngester
from sentinel.ingesters.service import IngestService
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_full_graph_integration import (
    _model_responses,
    _readonly_tool,
    _write_tool,
)

pytestmark = pytest.mark.integration


async def test_unclaimed_start_survives_restart_and_runs_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def interrupted_start(incident_id, state):
        raise RuntimeError("process stopped before scheduling")

    registry = SubscriberRegistry()
    service = IngestService(
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        start_run=interrupted_start,
    )
    trigger = ManualIngester().parse(
        {"description": "restart recovery", "severity": "sev2", "reported_by": "alice"}
    )
    with pytest.raises(RuntimeError, match="before scheduling"):
        await service.ingest(trigger)

    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.find_active_incident_by_fingerprint(trigger.fingerprint)
        assert incident is not None
        incident_id = incident.id
        assert incident.start_dispatch == "queued"

    await resume_scan(session_factory, DEFAULT_TENANT_ID, registry)
    graph = AsyncMock()
    runtime = IncidentRuntime(
        graph=graph,
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    await asyncio.gather(runtime.recover_queued_starts(), runtime.recover_queued_starts())
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()
    state, config = graph.ainvoke.await_args.args
    assert state["incident_id"] == incident_id
    assert state["correlation_id"] == trigger.correlation_id
    assert state["trigger"].kind == "manual"
    assert state["trigger"].payload == trigger.alert_payload
    assert config["configurable"]["thread_id"] == f"{DEFAULT_TENANT_ID}:{incident_id}"
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.get_incident(incident_id)
        assert incident is not None
        assert incident.status == "open"
        assert incident.start_dispatch == "claimed"


async def test_recovered_start_reaches_real_graph_recommendation(
    session_factory: async_sessionmaker[AsyncSession],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    async def interrupted_start(incident_id, state):
        raise RuntimeError("process stopped")

    registry = SubscriberRegistry()
    service = IngestService(
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        start_run=interrupted_start,
    )
    trigger = ManualIngester().parse(
        {"description": "graph recovery", "severity": "sev2", "reported_by": "alice"}
    )
    with pytest.raises(RuntimeError, match="process stopped"):
        await service.ingest(trigger)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        queued = await repo.find_active_incident_by_fingerprint(trigger.fingerprint)
        assert queued is not None
        incident_id = queued.id
    deps = WriteNodeDeps(
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        chat_model=make_chat_model(_model_responses()),
        k8s_readonly=make_k8s_client([_readonly_tool("Running")]),
        k8s_write=make_k8s_client([_write_tool()]),
        archiver=fake_archiver,
    )
    runtime = IncidentRuntime(
        graph=build_incident_graph(deps, InMemorySaver()),
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    await resume_scan(session_factory, DEFAULT_TENANT_ID, registry)
    await runtime.recover_queued_starts()
    await asyncio.wait_for(runtime.wait_idle(), timeout=20)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.get_incident(incident_id)
        assert incident is not None
        assert incident.start_dispatch == "claimed"
        assert incident.status == "escalated"
        assert await repo.pending_approval(incident.id) is None
        assert await repo.list_remediations(incident.id) == []


async def test_claimed_start_is_not_replayed_after_restart(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def interrupted_start(incident_id, state):
        raise RuntimeError("process stopped")

    service = IngestService(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        start_run=interrupted_start,
    )
    trigger = ManualIngester().parse(
        {"description": "claimed recovery", "severity": "sev2", "reported_by": "alice"}
    )
    with pytest.raises(RuntimeError, match="process stopped"):
        await service.ingest(trigger)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.find_active_incident_by_fingerprint(trigger.fingerprint)
        assert incident is not None
        incident_id = incident.id
        assert await repo.claim_incident_start(incident_id)

    await resume_scan(session_factory, DEFAULT_TENANT_ID, SubscriberRegistry())
    graph = AsyncMock()
    runtime = IncidentRuntime(
        graph=graph,
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    await runtime.recover_queued_starts()
    await runtime.wait_idle()
    graph.ainvoke.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.get_incident(incident_id)
        assert incident is not None
        assert incident.status == "failed"


async def test_dispatcher_recovers_start_without_restart(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def interrupted_start(incident_id, state):
        raise RuntimeError("scheduling failed")

    registry = SubscriberRegistry()
    service = IngestService(
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        start_run=interrupted_start,
    )
    trigger = ManualIngester().parse(
        {"description": "dispatcher recovery", "severity": "sev2", "reported_by": "alice"}
    )
    with pytest.raises(RuntimeError, match="scheduling failed"):
        await service.ingest(trigger)
    graph = AsyncMock()
    invoked = asyncio.Event()

    async def run_graph(state, config):
        invoked.set()

    graph.ainvoke.side_effect = run_graph
    runtime = IncidentRuntime(
        graph=graph,
        session_factory=session_factory,
        registry=registry,
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    stop = asyncio.Event()
    dispatcher = asyncio.create_task(runtime.run_start_dispatcher(stop))
    try:
        await asyncio.wait_for(invoked.wait(), timeout=10)
        await runtime.wait_idle()
        graph.ainvoke.assert_awaited_once()
    finally:
        stop.set()
        await dispatcher
        await runtime.aclose()


async def test_failed_ingestion_rolls_back_queued_start(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    start = AsyncMock()
    service = IngestService(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        start_run=start,
    )
    trigger = ManualIngester().parse(
        {"description": "rollback", "severity": "invalid", "reported_by": "alice"}
    )
    with pytest.raises(IntegrityError):
        await service.ingest(trigger)
    start.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        assert await repo.queued_incident_starts() == []
        assert (await session.execute(select(Incident))).scalars().all() == []
        assert (await session.execute(select(Event))).scalars().all() == []


async def test_queued_start_claim_is_tenant_scoped(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def interrupted_start(incident_id, state):
        raise RuntimeError("process stopped")

    service = IngestService(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        start_run=interrupted_start,
    )
    trigger = ManualIngester().parse(
        {"description": "tenant scoped", "severity": "sev2", "reported_by": "alice"}
    )
    with pytest.raises(RuntimeError, match="process stopped"):
        await service.ingest(trigger)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.find_active_incident_by_fingerprint(trigger.fingerprint)
        assert incident is not None
        incident_id = incident.id
    async with tenant_scoped(session_factory, uuid4()) as (_session, repo):
        assert await repo.queued_incident_starts() == []
        assert not await repo.claim_incident_start(incident_id)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        assert await repo.claim_incident_start(incident_id)
