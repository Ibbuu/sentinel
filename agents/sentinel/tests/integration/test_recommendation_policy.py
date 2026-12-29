"""Verify the production graph's recommendation-only boundary."""

import json
from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Approval, Incident, Remediation
from sentinel.graph.builder import build_incident_graph
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import ApprovalDecision, ProposedAction
from sentinel.tests.integration.test_full_graph_integration import (
    _config,
    _deps,
    _initial,
    _model_responses,
)

pytestmark = pytest.mark.integration


class ForbiddenWriteClient:
    async def get_tools(self) -> list[BaseTool]:
        raise AssertionError("recommendation-only graph accessed the write client")


def _readonly_deps(deps) -> ReadOnlyNodeDeps:
    return ReadOnlyNodeDeps(
        session_factory=deps.session_factory,
        registry=deps.registry,
        tenant_id=deps.tenant_id,
        chat_model=deps.chat_model,
        k8s_readonly=deps.k8s_readonly,
        archiver=deps.archiver,
    )


async def test_new_incident_escalates_without_approval_or_write(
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
    graph = build_incident_graph(_readonly_deps(deps), InMemorySaver())
    result = await graph.ainvoke(_initial(incident_id, correlation_id), _config(incident_id))
    assert "__interrupt__" not in result
    assert result["recommendation"] == "Raise the cartservice memory limit if it recurs."
    assert result["proposed_action"] is None
    assert (
        await db_session.execute(select(Incident.status).where(Incident.id == incident_id))
    ).scalar_one() == "escalated"
    for model in (Approval, Remediation):
        assert (
            await db_session.execute(
                select(func.count()).select_from(model).where(model.incident_id == incident_id)
            )
        ).scalar_one() == 0


async def test_approved_checkpoint_is_blocked_and_escalated(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    deps = _deps(
        session_factory,
        make_chat_model([AIMessage(content="RCA")]),
        make_k8s_client,
        fake_archiver,
    )
    graph = build_incident_graph(_readonly_deps(deps), InMemorySaver())
    state = _initial(incident_id, correlation_id)
    state["approval"] = ApprovalDecision(
        approval_id=uuid4(), decision="approved", decided_by="operator"
    )
    state["proposed_action"] = ProposedAction(action_type="pods_delete", action_input={})
    state["recommendation"] = "Review the pod."
    config = _config(incident_id)
    await graph.aupdate_state(config, state, as_node="risk")
    result = await graph.ainvoke(None, config)
    assert result["remediation_policy_blocked"] is True
    assert "previous executor" in result["recommendation"]
    assert (
        await db_session.execute(select(Incident.status).where(Incident.id == incident_id))
    ).scalar_one() == "escalated"
    assert "Remediation disabled" in fake_archiver.writes[0][1].decode()


async def test_model_reported_health_does_not_close_incident(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
    fake_archiver: Any,
) -> None:
    incident_id, correlation_id = incident
    responses = _model_responses()
    responses[3] = AIMessage(
        content=json.dumps(
            {
                "hypothesis": "Service appears healthy",
                "confidence": 0.9,
                "remediable": False,
                "already_resolved": True,
                "recommendation": "Review service health.",
            }
        )
    )
    deps = _deps(session_factory, make_chat_model(responses), make_k8s_client, fake_archiver)
    deps.k8s_write = ForbiddenWriteClient()
    graph = build_incident_graph(deps, InMemorySaver())
    result = await graph.ainvoke(_initial(incident_id, correlation_id), _config(incident_id))
    assert result["resolved"] is False
    assert "not independently verified" in result["recommendation"]
    assert (
        await db_session.execute(select(Incident.status).where(Incident.id == incident_id))
    ).scalar_one() == "escalated"
