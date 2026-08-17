"""Automation node (design §4.5).

Executes the single remediation the operator approved, using the
**write-scoped** MCP client (``WriteNodeDeps``). It is deterministic — the
action was already decided by the risk node — so it just looks up the write
tool named by ``proposed_action.action_type`` and invokes it with
``action_input``. One action per invocation; writes a ``remediations`` row
and emits ``RemediationExecuted``. Reached only when the graph resumed with
``approved`` (the risk→automation edge); rejection routes straight to the
RCA sink.
"""

import json
from typing import Any

from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.deps import WriteNodeDeps
from sentinel.graph.state import IncidentState, RemediationResult


async def automation(state: IncidentState, deps: WriteNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    proposed = state["proposed_action"]
    approval = state["approval"]
    assert proposed is not None and approval is not None  # guaranteed by the approved edge

    tools = await deps.k8s_write.get_tools()
    tool = next((t for t in tools if t.name == proposed.action_type), None)

    status = "succeeded"
    output: dict[str, Any]
    if tool is None:
        status = "failed"
        output = {"error": f"no write tool named {proposed.action_type!r}"}
    else:
        action_input = dict(proposed.action_input)
        # resources_create_or_update wants the manifest as a YAML/JSON *string*;
        # the agent sometimes emits it as a JSON object. JSON is valid YAML, so
        # serialize it rather than fail the apply (ADR 0012).
        manifest = action_input.get("resource")
        if isinstance(manifest, dict | list):
            action_input["resource"] = json.dumps(manifest)
        try:
            result = await tool.ainvoke(action_input)
            output = {"result": str(getattr(result, "content", result))}
        except Exception as exc:  # noqa: BLE001 — a failed remediation is a recorded outcome
            status = "failed"
            output = {"error": str(exc)}

    async with deps.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, deps.tenant_id)
        remediation = await repo.add_remediation(
            incident_id=incident_id,
            approval_id=approval.approval_id,
            action_type=proposed.action_type,
            action_input=proposed.action_input,
            action_output=output,
            status=status,
        )
        remediation_id = remediation.id
        await emit(
            session,
            build_event(
                EventType.REMEDIATION_EXECUTED,
                tenant_id=deps.tenant_id,
                correlation_id=state["correlation_id"],
                aggregate_type="remediation",
                aggregate_id=remediation_id,
                payload={
                    "remediation_id": str(remediation_id),
                    "incident_id": str(incident_id),
                    "action_type": proposed.action_type,
                    "status": status,
                },
                actor="automation-agent",
            ),
            deps.registry,
        )

    return {
        "remediation_result": RemediationResult(remediation_id=remediation_id, status=status),
        # Count executed remediations so the graph can cap its attempts before
        # escalating to a human (ADR 0012).
        "remediation_attempts": state.get("remediation_attempts", 0) + 1,
    }
