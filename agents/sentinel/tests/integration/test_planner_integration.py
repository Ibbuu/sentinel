"""Integration test for the planner node against a real Postgres."""

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import Event as EventRow
from sentinel.db.models import Plan as PlanRow
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.nodes.planner import planner
from sentinel.graph.state import TriggerRef
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.integration


async def test_planner_writes_plan_row_and_emits_event(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    incident: tuple[UUID, UUID],
    sample_tool: BaseTool,
    make_chat_model: Callable[[Sequence[BaseMessage]], Any],
    make_k8s_client: Callable[[Sequence[BaseTool]], Any],
) -> None:
    incident_id, correlation_id = incident
    model = make_chat_model(
        [AIMessage(content=f'[{{"tool":"{sample_tool.name}","rationale":"check the pod"}}]')]
    )
    deps = ReadOnlyNodeDeps(
        session_factory=session_factory,
        registry=SubscriberRegistry(),
        tenant_id=DEFAULT_TENANT_ID,
        chat_model=model,
        k8s_readonly=make_k8s_client([sample_tool]),
    )
    state: dict[str, Any] = {
        "tenant_id": DEFAULT_TENANT_ID,
        "incident_id": incident_id,
        "correlation_id": correlation_id,
        "trigger": TriggerRef(kind="alert", payload={"alertname": "PodDown"}),
    }

    result = await planner(state, deps)  # type: ignore[arg-type]

    assert result["plan"].steps == [f"{sample_tool.name}: check the pod"]

    plans = (
        (await db_session.execute(select(PlanRow).where(PlanRow.incident_id == incident_id)))
        .scalars()
        .all()
    )
    assert len(plans) == 1
    assert plans[0].steps == {"steps": [{"tool": sample_tool.name, "rationale": "check the pod"}]}

    events = (
        await db_session.execute(
            select(func.count()).select_from(EventRow).where(EventRow.event_type == "PlanGenerated")
        )
    ).scalar_one()
    assert events == 1
