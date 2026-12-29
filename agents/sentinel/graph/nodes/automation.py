"""Recommendation-only graph node and retained legacy write implementation.

The production graph uses only ``recommendation_only_automation``. The former
write implementation remains for recovery-related tests and future safety
work; wiring it back into the graph requires a new reviewed decision.
"""

import json
from typing import Any

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.deps import ReadOnlyNodeDeps, WriteNodeDeps
from sentinel.graph.state import IncidentState, RemediationResult


async def recommendation_only_automation(
    state: IncidentState, deps: ReadOnlyNodeDeps
) -> dict[str, Any]:
    """Block execution when an older checkpoint reaches the automation node."""
    recommendation = state.get("recommendation") or "Seek operator review."
    return {
        "remediation_policy_blocked": True,
        "verification_result": None,
        "recommendation": (
            f"{recommendation}\n\n"
            "The approved action was not executed by this run: direct remediation is disabled. "
            "A previous executor may already have sent a request; reconcile its outcome."
        ),
    }


async def automation(state: IncidentState, deps: WriteNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    proposed = state["proposed_action"]
    approval = state["approval"]
    assert proposed is not None and approval is not None  # guaranteed by the approved edge

    tools = await deps.k8s_write.get_tools()
    tool = next((t for t in tools if t.name == proposed.action_type), None)

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        intent = await repo.create_remediation_intent(
            incident_id=incident_id,
            approval_id=approval.approval_id,
            action_type=proposed.action_type,
            action_input=proposed.action_input,
        )
        if intent is None:
            existing = await repo.get_remediation_intent(approval.approval_id)
            if existing is None:
                raise RuntimeError(
                    f"remediation intent disappeared for approval {approval.approval_id}"
                )
            if (
                existing.incident_id != incident_id
                or existing.action_type != proposed.action_type
                or existing.action_input != proposed.action_input
            ):
                raise RuntimeError(
                    f"remediation intent conflicts with approval {approval.approval_id}"
                )
            status = "unknown" if existing.status == "executing" else existing.status
            return {
                "remediation_result": RemediationResult(remediation_id=existing.id, status=status),
                "remediation_attempts": state.get("remediation_attempts", 0) + 1,
            }
        remediation_id = intent.id
        if intent.status == "blocked":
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
                        "status": "blocked",
                    },
                    actor="automation-agent",
                ),
                deps.registry,
            )
            return {
                "remediation_result": RemediationResult(
                    remediation_id=remediation_id, status="blocked"
                ),
                "remediation_attempts": state.get("remediation_attempts", 0) + 1,
            }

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
            content = str(getattr(result, "content", result))
            if (
                getattr(result, "status", None) == "error"
                or getattr(result, "isError", False)
                or (isinstance(result, dict) and result.get("isError") is True)
            ):
                status = "unknown"
                output = {"error": content}
            else:
                output = {"result": content}
        except Exception as exc:  # noqa: BLE001 — a write error may have an unknown outcome
            status = "unknown"
            output = {"error": str(exc)}

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        if status == "unknown":
            await repo.write_gate()
        await repo.finish_remediation_intent(remediation_id, status=status, output=output)
        if status == "unknown":
            await repo.pause_writes(actor="automation-agent", reason="unknown remediation outcome")
            await emit(
                session,
                build_event(
                    EventType.WRITE_GATE_CHANGED,
                    tenant_id=deps.tenant_id,
                    correlation_id=state["correlation_id"],
                    aggregate_type="tenant",
                    aggregate_id=deps.tenant_id,
                    payload={"paused": True, "reason": "unknown remediation outcome"},
                    actor="automation-agent",
                ),
                deps.registry,
            )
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
