"""Integration test for the chunk-3 investigation subgraph end to end:
START → supervisor → planner → kubernetes → supervisor → END.
"""

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Evidence
from sentinel.db.models import Plan as PlanRow
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import build_investigation_graph
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import TriggerRef
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def test_subgraph_plans_then_investigates(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    sample_tool: BaseTool,
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
) -> None:
    incident_id, correlation_id = incident
    # One shared model serves the whole subchain: plan JSON (planner), then a
    # tool call + final answer (kubernetes ReAct loop).
    model = make_chat_model(
        [
            AIMessage(content=f'[{{"tool":"{sample_tool.name}","rationale":"check"}}]'),
            AIMessage(
                content="",
                tool_calls=[{"name": sample_tool.name, "args": {"pod_name": "cart"}, "id": "c1"}],
            ),
            AIMessage(content="Root cause: OOMKilled."),
        ]
    )
    deps = ReadOnlyNodeDeps(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        chat_model=model,
        k8s_readonly=make_k8s_client([sample_tool]),
    )
    graph = build_investigation_graph(deps)

    initial: dict[str, Any] = {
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
    final = await graph.ainvoke(initial)

    assert final["plan"] is not None
    assert len(final["evidence"]) == 1

    plans = (
        (await db_session.execute(select(PlanRow).where(PlanRow.incident_id == incident_id)))
        .scalars()
        .all()
    )
    assert len(plans) == 1

    evidence = (
        (await db_session.execute(select(Evidence).where(Evidence.incident_id == incident_id)))
        .scalars()
        .all()
    )
    assert len(evidence) == 1
