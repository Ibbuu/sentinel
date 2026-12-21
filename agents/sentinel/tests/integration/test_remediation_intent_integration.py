"""Durable remediation intents and ambiguous write outcomes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.startup import resume_scan
from sentinel.db.repository import tenant_scoped
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.builder import route_after_automation
from sentinel.graph.nodes.automation import automation
from sentinel.graph.nodes.rca_sink import _final_status
from sentinel.graph.state import ApprovalDecision, ProposedAction, VerificationResult
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_full_graph_integration import _initial

pytestmark = pytest.mark.integration


async def _state(session_factory: async_sessionmaker[AsyncSession]):
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        incident = await repo.add_incident(
            correlation_id=uuid4(), status="open", alert_source="manual", alert_payload={}
        )
        approval = await repo.add_approval(
            incident_id=incident.id,
            proposed_action={"action_type": "pods_delete", "action_input": {"name": "cart"}},
            reason="test",
            expected_impact="test",
            risk_score=0.1,
            rollback_plan="test",
            verification={"checks": []},
        )
        await repo.decide_approval(
            approval_id=approval.id, decision="approved", decided_by="alice", notes=None
        )
        state = _initial(incident.id, incident.correlation_id)
        state["approval"] = ApprovalDecision(
            approval_id=approval.id, decision="approved", decided_by="alice"
        )
        state["proposed_action"] = ProposedAction(
            action_type="pods_delete", action_input={"name": "cart"}
        )
        return state


def _deps(session_factory: async_sessionmaker[AsyncSession], tool):
    return SimpleNamespace(
        session_factory=session_factory,
        tenant_id=DEFAULT_TENANT_ID,
        registry=SubscriberRegistry(),
        k8s_write=SimpleNamespace(get_tools=AsyncMock(return_value=[tool])),
    )


async def test_intent_precedes_write_and_same_approval_never_reexecutes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    calls = 0

    async def write(_input):
        nonlocal calls
        calls += 1
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            rows = await repo.list_remediations(state["incident_id"])
            assert len(rows) == 1 and rows[0].status == "executing"
        return "deleted"

    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(side_effect=write))
    deps = _deps(session_factory, tool)
    first = await automation(state, deps)
    second = await automation(state, deps)
    assert calls == 1
    assert first["remediation_result"].remediation_id == second["remediation_result"].remediation_id
    assert second["remediation_result"].status == "succeeded"


async def test_ambiguous_exception_escalates_without_verification_or_retry(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    tool = SimpleNamespace(
        name="pods_delete", ainvoke=AsyncMock(side_effect=TimeoutError("response lost"))
    )
    deps = _deps(session_factory, tool)
    result = await automation(state, deps)
    state.update(result)
    assert result["remediation_result"].status == "unknown"
    assert route_after_automation(state) == "escalate"
    await automation(state, deps)
    tool.ainvoke.assert_awaited_once()


async def test_crash_leaves_intent_unknown_and_cannot_replay(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    entered = asyncio.Event()

    async def interrupted(_input):
        entered.set()
        await asyncio.Event().wait()

    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(side_effect=interrupted))
    deps = _deps(session_factory, tool)
    task = asyncio.create_task(automation(state, deps))
    await asyncio.wait_for(entered.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await resume_scan(session_factory, DEFAULT_TENANT_ID)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        rows = await repo.list_remediations(state["incident_id"])
        assert len(rows) == 1 and rows[0].status == "unknown"
        incident = await repo.get_incident(state["incident_id"])
        assert incident is not None and incident.status == "escalated"
    result = await automation(state, deps)
    assert result["remediation_result"].status == "unknown"
    tool.ainvoke.assert_awaited_once()


async def test_error_result_is_unknown_and_cannot_be_retried(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    response = SimpleNamespace(status="error", content="request timed out")
    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(return_value=response))
    result = await automation(state, _deps(session_factory, tool))
    state.update(result)
    assert result["remediation_result"].status == "unknown"
    assert route_after_automation(state) == "escalate"
    state["verification_result"] = VerificationResult(verification_id=uuid4(), outcome="succeeded")
    assert _final_status(state) == "escalated"


async def test_concurrent_execution_cannot_send_duplicate_write(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def write(_input):
        entered.set()
        await release.wait()
        return "done"

    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(side_effect=write))
    deps = _deps(session_factory, tool)
    first = asyncio.create_task(automation(state, deps))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        duplicate = await automation(state, deps)
        assert duplicate["remediation_result"].status == "unknown"
    finally:
        release.set()
        await first
    tool.ainvoke.assert_awaited_once()


async def test_conflicting_action_is_not_treated_as_existing_intent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(return_value="done"))
    deps = _deps(session_factory, tool)
    await automation(state, deps)
    state["proposed_action"] = ProposedAction(
        action_type="pods_delete", action_input={"name": "other"}
    )
    with pytest.raises(RuntimeError, match="intent conflicts"):
        await automation(state, deps)
    tool.ainvoke.assert_awaited_once()
