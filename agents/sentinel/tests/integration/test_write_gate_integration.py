"""Durable tenant write gate and approval behavior."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.runtime import ApprovalResumeNotReviewable
from sentinel.api.startup import resume_scan
from sentinel.db.models import Event, Tenant
from sentinel.db.repository import WriteGateConflict, tenant_scoped
from sentinel.events.catalog import EventType
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.nodes.automation import automation
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_durable_approval_integration import _approval, _runtime
from sentinel.tests.integration.test_remediation_intent_integration import _deps, _state

pytestmark = pytest.mark.integration


async def test_paused_gate_holds_approved_decision_for_review(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="takeover")
    runtime, graph = _runtime(session_factory, approval_id)
    await runtime.decide(approval_id, decision="approved", decided_by="operator", notes=None)
    graph.ainvoke.assert_not_awaited()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        approval = await repo.get_approval(approval_id)
        assert approval is not None and approval.resume_dispatch == "review"
    with pytest.raises(ApprovalResumeNotReviewable):
        await runtime.confirm_approval_resume(
            approval_id, confirmed_by="admin", justification="reviewed"
        )
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.unpause_writes(actor="admin", reason="reconciled")
    await runtime.dispatch_queued_approvals()
    graph.ainvoke.assert_not_awaited()
    await runtime.confirm_approval_resume(
        approval_id, confirmed_by="admin", justification="action reviewed"
    )
    await runtime.wait_idle()
    graph.ainvoke.assert_awaited_once()


async def test_paused_gate_blocks_actual_write_after_approval(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(return_value="done"))
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="takeover")
    result = await automation(state, _deps(session_factory, tool))
    assert result["remediation_result"].status == "blocked"
    tool.ainvoke.assert_not_awaited()


async def test_pause_moves_existing_queued_approvals_to_review(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    runtime, graph = _runtime(session_factory, approval_id)
    graph.aget_state.return_value = SimpleNamespace(tasks=[])
    await runtime.decide(approval_id, decision="approved", decided_by="operator", notes=None)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="takeover")
        approval = await repo.get_approval(approval_id)
        assert approval is not None and approval.resume_dispatch == "review"


async def test_rejection_remains_available_when_paused(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="takeover")
    runtime, graph = _runtime(session_factory, approval_id)
    await runtime.decide(approval_id, decision="rejected", decided_by="operator", notes=None)
    await asyncio.wait_for(runtime.wait_idle(), timeout=10)
    graph.ainvoke.assert_awaited_once()


async def test_unknown_remediation_pauses_and_requires_reconciliation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    tool = SimpleNamespace(
        name="pods_delete", ainvoke=AsyncMock(side_effect=TimeoutError("response lost"))
    )
    result = await automation(state, _deps(session_factory, tool))
    remediation_id = result["remediation_result"].remediation_id
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        assert (await repo.write_gate()).paused
        with pytest.raises(WriteGateConflict, match="unreconciled"):
            await repo.unpause_writes(actor="admin", reason="safe")
        assert await repo.reconcile_remediation(
            remediation_id, actor="admin", reason="external outcome investigated"
        )
        await repo.unpause_writes(actor="admin", reason="former executor stopped")
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        assert not (await repo.write_gate()).paused
        assert await repo.unresolved_remediations() == []
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _repo):
        events = (
            (
                await session.execute(
                    select(Event).where(Event.event_type == EventType.WRITE_GATE_CHANGED.value)
                )
            )
            .scalars()
            .all()
        )
        assert any(event.event_metadata["actor"] == "automation-agent" for event in events)


async def test_interrupted_remediation_pauses_gate_on_startup(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    entered = asyncio.Event()

    async def write(_input):
        entered.set()
        await asyncio.Event().wait()

    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(side_effect=write))
    task = asyncio.create_task(automation(state, _deps(session_factory, tool)))
    await asyncio.wait_for(entered.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await resume_scan(session_factory, DEFAULT_TENANT_ID, SubscriberRegistry())
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, repo):
        assert (await repo.write_gate()).paused
        assert len(await repo.unresolved_remediations()) == 1
        events = (
            (
                await session.execute(
                    select(Event).where(Event.event_type == EventType.WRITE_GATE_CHANGED.value)
                )
            )
            .scalars()
            .all()
        )
        assert any(event.event_metadata["actor"] == "startup-reconcile" for event in events)


async def test_pause_cannot_retract_inflight_write_or_unpause_while_executing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    state = await _state(session_factory)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def write(_input):
        entered.set()
        await finish.wait()
        return "done"

    tool = SimpleNamespace(name="pods_delete", ainvoke=AsyncMock(side_effect=write))
    task = asyncio.create_task(automation(state, _deps(session_factory, tool)))
    await asyncio.wait_for(entered.wait(), timeout=10)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="investigation")
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        with pytest.raises(WriteGateConflict, match="executing"):
            await repo.unpause_writes(actor="admin", reason="too soon")
    finish.set()
    result = await asyncio.wait_for(task, timeout=10)
    assert result["remediation_result"].status == "succeeded"
    tool.ainvoke.assert_awaited_once()
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.unpause_writes(actor="admin", reason="write completed")


async def test_missing_gate_reads_without_inserting_and_defaults_paused(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant_id = uuid4()
    async with session_factory.begin() as session:
        session.add(Tenant(id=tenant_id, name="new-tenant"))
    async with tenant_scoped(session_factory, tenant_id) as (_session, repo):
        assert await repo.read_write_gate() is None
    async with tenant_scoped(session_factory, tenant_id) as (_session, repo):
        assert await repo.read_write_gate() is None
        assert (await repo.write_gate()).paused


async def test_pause_serializes_with_approval_submission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _incident_id, approval_id = await _approval(session_factory)
    started = asyncio.Event()

    async def submit() -> None:
        async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
            started.set()
            await repo.submit_approval_decision(
                approval_id, decision="approved", decided_by="operator", notes=None
            )

    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        await repo.pause_writes(actor="admin", reason="takeover")
        task = asyncio.create_task(submit())
        await asyncio.wait_for(started.wait(), timeout=10)
        await asyncio.sleep(0.1)
        assert not task.done()
    await asyncio.wait_for(task, timeout=10)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        approval = await repo.get_approval(approval_id)
        assert approval is not None and approval.resume_dispatch == "review"
