"""Integration tests for the Kubernetes investigation node.

These confirm the decision-2 contract against a real Postgres: one evidence
row + EvidenceCollected event per tool call (via the on_tool_end /
on_tool_error callbacks), including failed calls — and that a failed call
does not abort the investigation.
"""

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool, tool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Event as EventRow
from sentinel.db.models import Evidence
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.nodes.kubernetes import kubernetes
from sentinel.graph.state import Plan, TriggerRef
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


def _state(incident_id: UUID, correlation_id: UUID) -> dict[str, Any]:
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "incident_id": incident_id,
        "correlation_id": correlation_id,
        "trigger": TriggerRef(kind="alert", payload={"alertname": "PodDown"}),
        "plan": Plan(plan_id=uuid4(), steps=["get_pod_status: check the pod"]),
        "evidence": [],
        "hypothesis": None,
        "proposed_action": None,
        "approval": None,
        "remediation_result": None,
        "verification_result": None,
        "messages": [],
    }


def _deps(
    session_factory: async_sessionmaker[AsyncSession], model: Any, client: Any
) -> ReadOnlyNodeDeps:
    return ReadOnlyNodeDeps(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        chat_model=model,
        k8s_readonly=client,
    )


async def test_one_evidence_row_per_tool_call(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    sample_tool: BaseTool,
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
) -> None:
    incident_id, correlation_id = incident
    model = make_chat_model(
        [
            AIMessage(
                content="",
                tool_calls=[{"name": sample_tool.name, "args": {"pod_name": "cart"}, "id": "c1"}],
            ),
            AIMessage(
                content="",
                tool_calls=[{"name": sample_tool.name, "args": {"pod_name": "cart"}, "id": "c2"}],
            ),
            AIMessage(content="Root cause: OOMKilled."),
        ]
    )
    deps = _deps(session_factory, model, make_k8s_client([sample_tool]))
    result = await kubernetes(_state(incident_id, correlation_id), deps)

    assert len(result["evidence"]) == 2
    rows = (
        (await db_session.execute(select(Evidence).where(Evidence.incident_id == incident_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert all(r.tool_name == sample_tool.name for r in rows)
    assert all("output" in r.payload for r in rows)

    events = (
        await db_session.execute(
            select(func.count())
            .select_from(EventRow)
            .where(EventRow.event_type == "EvidenceCollected")
        )
    ).scalar_one()
    assert events == 2


async def test_failed_tool_call_is_recorded_and_does_not_abort(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
) -> None:
    incident_id, correlation_id = incident

    @tool
    def flaky(pod_name: str) -> str:
        """Look up a pod."""
        raise RuntimeError("cluster unreachable")

    model = make_chat_model(
        [
            AIMessage(
                content="", tool_calls=[{"name": "flaky", "args": {"pod_name": "a"}, "id": "c1"}]
            ),
            AIMessage(
                content="", tool_calls=[{"name": "flaky", "args": {"pod_name": "b"}, "id": "c2"}]
            ),
            AIMessage(content="Done despite the error."),
        ]
    )
    deps = _deps(session_factory, model, make_k8s_client([flaky]))
    result = await kubernetes(_state(incident_id, correlation_id), deps)

    assert len(result["evidence"]) == 2  # both recorded, node did not raise
    rows = (
        (await db_session.execute(select(Evidence).where(Evidence.incident_id == incident_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert all("error" in r.payload for r in rows)
    assert any("cluster unreachable" in str(r.payload["error"]) for r in rows)
