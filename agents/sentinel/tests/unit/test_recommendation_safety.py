"""The recommendation-only boundary applies even to resumed checkpoints."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sentinel.graph.nodes.automation import recommendation_only_automation
from sentinel.graph.state import ApprovalDecision, ProposedAction, TriggerRef, new_incident_state


@pytest.mark.asyncio
async def test_previously_approved_action_never_calls_write_tools() -> None:
    state = new_incident_state(
        tenant_id=uuid4(),
        incident_id=uuid4(),
        correlation_id=uuid4(),
        trigger=TriggerRef(kind="manual"),
    )
    state["proposed_action"] = ProposedAction(
        action_type="resources_create_or_update",
        action_input={"resource": "sensitive configuration"},
    )
    state["approval"] = ApprovalDecision(
        approval_id=uuid4(), decision="approved", decided_by="operator"
    )
    state["recommendation"] = "Fix configuration through a pull request."
    deps = AsyncMock()

    result = await recommendation_only_automation(state, deps)

    deps.k8s_write.get_tools.assert_not_called()
    deps.session_factory.assert_not_called()
    assert result["verification_result"] is None
    assert "not executed" in result["recommendation"].lower()
    assert "previous" in result["recommendation"].lower()
