"""Integration tests for the full Phase 1 incident graph (chunk 4).

Runs the whole chain against a real Postgres with an in-memory checkpointer:
supervisor → planner → kubernetes → supervisor → risk →(interrupt)→
{automation → verification → rca_sink | rca_sink}. Covers the happy path,
the rejection path, a verification failure, and the interrupt-idempotency
guarantee (the risk node re-executes on resume but must not duplicate the
approval).
"""

import json
from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Approval, Incident, Remediation, Verification
from sentinel.db.models import Event as EventRow
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import build_incident_graph
from sentinel.graph.deps import WriteNodeDeps
from sentinel.graph.state import TriggerRef
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration

_RISK = {
    "hypothesis": "cartservice was OOMKilled",
    "confidence": 0.8,
    "action_type": "delete_pod",
    "action_input": {"pod_name": "cart"},
    "reason": "the pod is crashlooping after an OOM",
    "expected_impact": "the Deployment recreates the pod",
    "risk_score": 0.5,
    "rollback_plan": "no rollback needed for a pod delete",
    "verification": [
        {
            "tool": "get_pod_status",
            "args": {"pod_name": "cart"},
            "assertion": {"path": "status.phase", "equals": "Running"},
        }
    ],
}


def _readonly_tool(phase: str) -> BaseTool:
    @tool
    def get_pod_status(pod_name: str) -> str:
        """Get the status of a pod."""
        return json.dumps({"pod": pod_name, "status": {"phase": phase}})

    return get_pod_status


def _write_tool() -> BaseTool:
    @tool
    def delete_pod(pod_name: str) -> str:
        """Delete a pod so its Deployment recreates it."""
        return f"deleted pod {pod_name}"

    return delete_pod


def _model_responses() -> list[BaseMessage]:
    # planner, kubernetes tool-call, kubernetes final, risk assessment, rca text
    return [
        AIMessage(content='[{"tool":"get_pod_status","rationale":"check the pod"}]'),
        AIMessage(
            content="",
            tool_calls=[{"name": "get_pod_status", "args": {"pod_name": "cart"}, "id": "c1"}],
        ),
        AIMessage(content="Investigation complete."),
        AIMessage(content=json.dumps(_RISK)),
        AIMessage(content="# RCA\nThe pod was OOMKilled and recreated."),
    ]


def _initial(incident_id: UUID, correlation_id: UUID) -> dict[str, Any]:
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "incident_id": incident_id,
        "correlation_id": correlation_id,
        "trigger": TriggerRef(kind="alert", payload={"alertname": "PodDown"}),
        "plan": None,
        "evidence": [],
        "hypothesis": None,
        "proposed_action": None,
        "approval": None,
        "remediation_result": None,
        "verification_result": None,
        "messages": [],
    }


def _deps(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    archiver: Any,
    *,
    pod_status: str = "Running",
) -> WriteNodeDeps:
    return WriteNodeDeps(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        chat_model=model,
        k8s_readonly=make_k8s_client([_readonly_tool(pod_status)]),
        archiver=archiver,
        k8s_write=make_k8s_client([_write_tool()]),
    )


def _config(incident_id: UUID) -> dict[str, Any]:
    return {"configurable": {"thread_id": f"{DEFAULT_TENANT_ID}:{incident_id}"}}


async def _event_types(db_session: AsyncSession, correlation_id: UUID) -> set[str]:
    rows = (
        (
            await db_session.execute(
                select(EventRow.event_type).where(EventRow.correlation_id == correlation_id)
            )
        )
        .scalars()
        .all()
    )
    return set(rows)


async def test_happy_path_approve(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory, make_chat_model(_model_responses()), make_k8s_client, fake_archiver
    )
    graph = build_incident_graph(deps, InMemorySaver())
    config = _config(incident_id)

    paused = await graph.ainvoke(_initial(incident_id, correlation_id), config)
    assert "__interrupt__" in paused  # risk node paused for approval

    # The approval was requested (row + events) before the pause.
    pending = (
        await db_session.execute(select(Approval).where(Approval.incident_id == incident_id))
    ).scalar_one()
    assert pending.decision is None

    final = await graph.ainvoke(
        Command(resume={"decision": "approved", "decided_by": "alice"}), config
    )
    assert final.get("verification_result") is not None

    # Remediation executed, verification succeeded, incident closed.
    remediation = (
        await db_session.execute(select(Remediation).where(Remediation.incident_id == incident_id))
    ).scalar_one()
    assert remediation.status == "succeeded"
    verification = (
        await db_session.execute(
            select(Verification).where(Verification.incident_id == incident_id)
        )
    ).scalar_one()
    assert verification.outcome == "succeeded"
    incident_row = (
        await db_session.execute(select(Incident).where(Incident.id == incident_id))
    ).scalar_one()
    assert incident_row.status == "closed"
    assert len(fake_archiver.writes) == 1  # RCA archived to S3

    events = await _event_types(db_session, correlation_id)
    assert {
        "HypothesisGenerated",
        "ApprovalRequested",
        "ApprovalGranted",
        "RemediationExecuted",
        "VerificationSucceeded",
        "RCAGenerated",
        "IncidentClosed",
        "MemoryUpdated",
    } <= events


async def test_rejection_path_skips_automation(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory, make_chat_model(_model_responses()), make_k8s_client, fake_archiver
    )
    graph = build_incident_graph(deps, InMemorySaver())
    config = _config(incident_id)

    await graph.ainvoke(_initial(incident_id, correlation_id), config)
    await graph.ainvoke(Command(resume={"decision": "rejected", "decided_by": "alice"}), config)

    # No remediation, incident closed as failed_awaiting_human.
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(Remediation)
            .where(Remediation.incident_id == incident_id)
        )
    ).scalar_one()
    assert count == 0
    incident_row = (
        await db_session.execute(select(Incident).where(Incident.id == incident_id))
    ).scalar_one()
    assert incident_row.status == "failed_awaiting_human"
    events = await _event_types(db_session, correlation_id)
    assert "ApprovalRejected" in events
    assert "RemediationExecuted" not in events


async def test_verification_failure_marks_incident_failed(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    # The pod never returns to Running → the verification check fails.
    deps = _deps(
        session_factory,
        make_chat_model(_model_responses()),
        make_k8s_client,
        fake_archiver,
        pod_status="CrashLoopBackOff",
    )
    graph = build_incident_graph(deps, InMemorySaver())
    config = _config(incident_id)

    await graph.ainvoke(_initial(incident_id, correlation_id), config)
    await graph.ainvoke(Command(resume={"decision": "approved", "decided_by": "alice"}), config)

    verification = (
        await db_session.execute(
            select(Verification).where(Verification.incident_id == incident_id)
        )
    ).scalar_one()
    assert verification.outcome == "failed"
    incident_row = (
        await db_session.execute(select(Incident).where(Incident.id == incident_id))
    ).scalar_one()
    assert incident_row.status == "failed"


async def test_risk_node_is_idempotent_across_resume(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory, make_chat_model(_model_responses()), make_k8s_client, fake_archiver
    )
    graph = build_incident_graph(deps, InMemorySaver())
    config = _config(incident_id)

    await graph.ainvoke(_initial(incident_id, correlation_id), config)
    await graph.ainvoke(Command(resume={"decision": "approved", "decided_by": "alice"}), config)

    # The risk node ran twice (pause + resume) but created exactly one approval
    # and one hypothesis — the idempotency guard held.
    approvals = (
        await db_session.execute(
            select(func.count()).select_from(Approval).where(Approval.incident_id == incident_id)
        )
    ).scalar_one()
    assert approvals == 1

    approval_requested = (
        await db_session.execute(
            select(func.count())
            .select_from(EventRow)
            .where(EventRow.event_type == "ApprovalRequested")
        )
    ).scalar_one()
    assert approval_requested == 1


async def test_runs_with_async_postgres_saver(
    postgres_url: str,
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    """The production checkpointer: pause/resume persists via AsyncPostgresSaver
    (psycopg v3 on a raw postgresql:// conn string), not just in memory."""
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory, make_chat_model(_model_responses()), make_k8s_client, fake_archiver
    )
    raw_url = postgres_url.replace("+psycopg", "")

    async with AsyncPostgresSaver.from_conn_string(raw_url) as saver:
        await saver.setup()
        graph = build_incident_graph(deps, saver)
        config = _config(incident_id)
        paused = await graph.ainvoke(_initial(incident_id, correlation_id), config)
        assert "__interrupt__" in paused
        await graph.ainvoke(Command(resume={"decision": "approved", "decided_by": "alice"}), config)

    incident_row = (
        await db_session.execute(select(Incident).where(Incident.id == incident_id))
    ).scalar_one()
    assert incident_row.status == "closed"
