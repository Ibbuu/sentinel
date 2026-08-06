"""Unit tests for the graph state vocabulary."""

from uuid import uuid4

from sentinel.graph.state import (
    ApprovalDecision,
    IncidentState,
    Plan,
    TriggerRef,
)


def test_pointer_models_construct() -> None:
    trigger = TriggerRef(kind="manual", payload={"suspected_service": "cartservice"})
    assert trigger.kind == "manual"

    plan = Plan(plan_id=uuid4(), steps=["describe pod", "get events"])
    assert len(plan.steps) == 2

    decision = ApprovalDecision(approval_id=uuid4(), decision="approved", decided_by="alice")
    assert decision.notes is None


def test_incident_state_is_a_typeddict() -> None:
    state: IncidentState = {
        "tenant_id": uuid4(),
        "incident_id": uuid4(),
        "correlation_id": uuid4(),
        "trigger": TriggerRef(kind="alert"),
        "plan": None,
        "evidence": [],
        "hypothesis": None,
        "proposed_action": None,
        "approval": None,
        "remediation_result": None,
        "verification_result": None,
        "messages": [],
    }
    assert state["trigger"].kind == "alert"
    assert state["evidence"] == []
