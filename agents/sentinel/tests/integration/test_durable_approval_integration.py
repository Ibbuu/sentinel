"""Approval submissions and resume dispatch against real Postgres."""

import asyncio
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.runtime import (
    ApprovalAlreadyDecided,
    ApprovalResumeNotReviewable,
    IncidentRuntime,
)
from sentinel.api.startup import resume_scan
from sentinel.db.models import Event
from sentinel.db.repository import tenant_scoped
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import build_incident_graph
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_full_graph_integration import (
    _config,
    _deps,
    _initial,
    _model_responses,
)

pytestmark = pytest.mark.integration


async def _approval(session_factory: async_sessionmaker[AsyncSession]) -> tuple[UUID, UUID]:
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.add_incident(
            correlation_id=uuid4(), status="open", alert_source="manual", alert_payload={}
        )
        approval = await repo.add_approval(
            incident_id=incident.id,
            proposed_action={"action_type": "restart", "action_input": {}},
            reason="test",
            expected_impact="test",
            risk_score=0.1,
            rollback_plan="test",
            verification={"checks": []},
        )
        return incident.id, approval.id


def _runtime(session_factory: async_sessionmaker[AsyncSession], approval_id: UUID):
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        tasks=[
            SimpleNamespace(interrupts=[SimpleNamespace(value={"approval_id": str(approval_id)})])
        ]
    )
    runtime = IncidentRuntime(
        graph=graph,
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        identity_labels=[],
    )
    return runtime, graph


async def test_concurrent_decisions_commit_one_and_resume_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    results = await asyncio.gather(
        runtime.decide(approval_id, decision="approved", decided_by="alice", notes="approved"),
        runtime.decide(approval_id, decision="rejected", decided_by="bob", notes="rejected"),
        return_exceptions=True,
    )
    assert sum(result == incident_id for result in results) == 1
    assert sum(isinstance(result, ApprovalAlreadyDecided) for result in results) == 1
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None
        assert row.resume_dispatch == "claimed"
        assert row.decision_submitted_at is not None
        assert row.decision_request in (
            {"decision": "approved", "decided_by": "alice", "notes": "approved"},
            {"decision": "rejected", "decided_by": "bob", "notes": "rejected"},
        )
        events = (
            (
                await _session.execute(
                    select(Event).where(
                        Event.event_type == "ApprovalDecisionSubmitted",
                        Event.aggregate_id == approval_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 1
        assert events[0].payload["decision"] == row.decision_request["decision"]
        assert events[0].event_metadata["actor"] == row.decision_request["decided_by"]


async def test_queued_resume_requires_admin_confirmation_after_restart(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    graph.aget_state.return_value = SimpleNamespace(tasks=[])
    await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    await runtime.wait_idle()
    graph.ainvoke.assert_not_awaited()
    await resume_scan(session_factory, DEFAULT_TENANT_ID)
    runtime, graph = _runtime(session_factory, approval_id)
    await runtime.dispatch_queued_approvals()
    graph.ainvoke.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None and row.resume_dispatch == "review"
    await runtime.confirm_approval_resume(
        approval_id, confirmed_by="admin", justification="Previous executor stopped and reconciled"
    )
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None and row.incident_id == incident_id
        assert row.resume_dispatch == "claimed"
        assert row.resume_confirmed_by == "admin"
        assert row.resume_confirmation == "Previous executor stopped and reconciled"
        assert row.resume_confirmed_at is not None
        event = (
            await _session.execute(
                select(Event).where(
                    Event.event_type == "ApprovalResumeConfirmed", Event.aggregate_id == approval_id
                )
            )
        ).scalar_one()
        assert event.event_metadata["actor"] == "admin"
        assert event.payload["justification"] == "Previous executor stopped and reconciled"


async def test_decision_rolls_back_when_event_write_fails(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    monkeypatch.setattr(
        "sentinel.api.runtime.emit", AsyncMock(side_effect=RuntimeError("audit failure"))
    )
    with pytest.raises(RuntimeError, match="audit failure"):
        await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    graph.aget_state.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        approval = await repo.get_approval(approval_id)
        assert approval is not None and approval.decision_request is None


async def test_resume_confirmation_rolls_back_when_event_write_fails(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    graph.aget_state.return_value = SimpleNamespace(tasks=[])
    await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    await resume_scan(session_factory, DEFAULT_TENANT_ID)
    monkeypatch.setattr(
        "sentinel.api.runtime.emit", AsyncMock(side_effect=RuntimeError("audit failure"))
    )
    with pytest.raises(RuntimeError, match="audit failure"):
        await runtime.confirm_approval_resume(
            approval_id, confirmed_by="admin", justification="Previous executor stopped"
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        approval = await repo.get_approval(approval_id)
        assert approval is not None and approval.resume_dispatch == "review"
        assert approval.resume_confirmed_by is None


async def test_claimed_resume_is_not_replayed_after_restart(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()
    await resume_scan(session_factory, DEFAULT_TENANT_ID)
    runtime, graph = _runtime(session_factory, approval_id)
    await runtime.dispatch_queued_approvals()
    graph.ainvoke.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None and row.resume_dispatch == "claimed"
    with pytest.raises(ApprovalResumeNotReviewable):
        await runtime.confirm_approval_resume(
            approval_id, confirmed_by="admin", justification="Previous executor stopped"
        )


async def test_wrong_checkpoint_never_receives_a_decision(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, uuid4())
    await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    await runtime.dispatch_queued_approvals()
    graph.ainvoke.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None and row.resume_dispatch == "queued"


async def test_checkpoint_error_does_not_lose_accepted_decision(
    session_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    graph.aget_state.side_effect = RuntimeError("checkpoint unavailable")
    await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
    assert "graph.approval_dispatch_failed" in caplog.text
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.get_approval(approval_id)
        assert row is not None and row.resume_dispatch == "queued"
    graph.aget_state.side_effect = None
    await runtime.dispatch_queued_approvals()
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()


async def test_resume_waits_for_current_incident_run_to_finish(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    release = asyncio.Event()
    runtime._spawn(incident_id, release.wait())
    try:
        await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)
        graph.ainvoke.assert_not_awaited()
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            row = await repo.get_approval(approval_id)
            assert row is not None and row.resume_dispatch == "queued"
        release.set()
        await asyncio.wait_for(runtime.wait_idle(), timeout=10)
        await runtime.dispatch_queued_approvals()
        await asyncio.wait_for(runtime.wait_idle(), timeout=10)
        graph.ainvoke.assert_awaited_once()
    finally:
        release.set()
        await runtime.aclose()


async def test_admin_review_resumes_real_postgres_checkpoint_after_restart(
    postgres_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
    monkeypatch: pytest.MonkeyPatch,
    legacy_pending_approval_graph: None,
) -> None:
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory, make_chat_model(_model_responses()), make_k8s_client, fake_archiver
    )
    raw_url = postgres_url.replace("+psycopg", "")
    async with AsyncPostgresSaver.from_conn_string(raw_url) as saver:
        await saver.setup()
        graph = build_incident_graph(deps, saver)
        paused = await graph.ainvoke(_initial(incident_id, correlation_id), _config(incident_id))
        assert "__interrupt__" in paused
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            approval = await repo.pending_approval(incident_id)
            assert approval is not None
            approval_id = approval.id
        runtime = IncidentRuntime(
            graph=graph,
            session_factory=session_factory,
            registry=deps.registry,
            tenant_id=DEFAULT_TENANT_ID,
            identity_labels=[],
        )
        monkeypatch.setattr(runtime, "_try_dispatch_approvals", AsyncMock())
        await runtime.decide(approval_id, decision="approved", decided_by="alice", notes=None)

    await resume_scan(session_factory, DEFAULT_TENANT_ID, deps.registry)
    async with AsyncPostgresSaver.from_conn_string(raw_url) as saver:
        graph = build_incident_graph(deps, saver)
        runtime = IncidentRuntime(
            graph=graph,
            session_factory=session_factory,
            registry=deps.registry,
            tenant_id=DEFAULT_TENANT_ID,
            identity_labels=[],
        )
        await runtime.dispatch_queued_approvals()
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            approval = await repo.get_approval(approval_id)
            assert approval is not None and approval.resume_dispatch == "review"
            assert await repo.list_remediations(incident_id) == []
        await runtime.confirm_approval_resume(
            approval_id, confirmed_by="admin", justification="Previous executor reconciled"
        )
        await asyncio.wait_for(runtime.wait_idle(), timeout=20)
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            approval = await repo.get_approval(approval_id)
            assert approval is not None and approval.decision == "approved"
            assert approval.resume_confirmed_by == "admin"
            remediations = await repo.list_remediations(incident_id)
            assert remediations == []
            incident_row = await repo.get_incident(incident_id)
            assert incident_row is not None and incident_row.status == "escalated"
