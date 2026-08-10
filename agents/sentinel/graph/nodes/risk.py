"""Risk & Approval node (design §4.4, ADR 0006).

Produces a hypothesis and a proposed remediation, writes the pending
``approvals`` row (creating it here, not in the API — the node that writes
the row emits the event), emits ``ApprovalRequested``, then calls
``interrupt()`` to pause for a human decision. On resume it records the
decision and emits ``ApprovalGranted`` / ``ApprovalRejected``.

**Idempotency across the interrupt.** LangGraph re-executes this node from
the top on resume, so every line before ``interrupt()`` runs twice. To avoid
duplicating the hypothesis/approval (and the LLM call), the node first looks
for an existing pending approval: on the resume pass it finds one and skips
straight to ``interrupt()`` (which now returns the decision instead of
pausing).
"""

import json
from typing import Any
from uuid import UUID

from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langgraph.types import interrupt
from pydantic import BaseModel, Field, ValidationError

from sentinel.db.models import Approval
from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.checks import VerificationCheck
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import (
    ApprovalDecision,
    Hypothesis,
    IncidentState,
    ProposedAction,
)


class RiskError(RuntimeError):
    """The LLM produced an unparseable or invalid risk assessment."""


class RiskAssessment(BaseModel):
    """Structured output the risk LLM must produce."""

    hypothesis: str
    confidence: float = Field(ge=0.0, le=1.0)
    action_type: str
    action_input: dict[str, Any] = Field(default_factory=dict)
    reason: str
    expected_impact: str
    risk_score: float = Field(ge=0.0, le=1.0)
    rollback_plan: str
    verification: list[VerificationCheck]


def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        if stripped.endswith("```"):
            stripped = stripped.rsplit("```", 1)[0]
    return stripped.strip()


def parse_risk_assessment(content: str) -> RiskAssessment:
    try:
        data = json.loads(_strip_fences(content))
    except json.JSONDecodeError as exc:
        raise RiskError(f"risk assessment was not valid JSON: {exc}") from exc
    try:
        return RiskAssessment.model_validate(data)
    except ValidationError as exc:
        raise RiskError(f"risk assessment failed validation: {exc}") from exc


def _system_prompt() -> str:
    return (
        "You are the risk & approval agent. Given the collected evidence, "
        "produce a JSON object with exactly these fields: "
        '"hypothesis" (string), "confidence" (0..1), "action_type" (string, '
        'e.g. "delete_pod"), "action_input" (object), "reason" (string), '
        '"expected_impact" (string), "risk_score" (0..1), "rollback_plan" '
        '(string), and "verification" (a list of checks). Each check is '
        '{"tool": <read-only tool>, "args": {...}, "assertion": {"path": '
        "<dotted path into the tool result>, <operator>: <value>}}, where "
        "operator is one of equals, not_equals, contains, does_not_contain, "
        "greater_than, less_than, exists. Return only the JSON object."
    )


async def _assess(deps: ReadOnlyNodeDeps, state: IncidentState) -> RiskAssessment:
    """Prompt for the assessment, re-prompting once on a validation error —
    same pattern as the planner's ≤3-step rule (design §4.4)."""
    evidence_summary = "\n".join(f"- {e.tool_name} ({e.source})" for e in state.get("evidence", []))
    messages: list[AnyMessage] = [
        SystemMessage(_system_prompt()),
        HumanMessage(f"Evidence gathered:\n{evidence_summary}\nAssess and propose a remediation."),
    ]
    last_error: RiskError | None = None
    for _attempt in range(2):
        response = await deps.chat_model.ainvoke(messages)
        content = response.content if isinstance(response.content, str) else str(response.content)
        try:
            return parse_risk_assessment(content)
        except RiskError as exc:
            last_error = exc
            messages = [
                *messages,
                response,
                HumanMessage(f"That assessment was invalid: {exc}. Return corrected JSON."),
            ]
    raise RiskError(f"risk assessment failed after retry: {last_error}")


def _interrupt_payload(approval: Approval) -> dict[str, str]:
    """A lightweight reference (design §4.4): the approval id plus a one-line
    summary. The API reads the full row from the DB by ``approval_id`` — the
    interrupt payload deliberately does not duplicate it."""
    action = approval.proposed_action.get("action_type", "remediation")
    return {"approval_id": str(approval.id), "summary": f"{action}: {approval.reason}"}


async def risk(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    correlation_id = state["correlation_id"]

    async with deps.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, deps.tenant_id)
        existing = await repo.pending_approval(incident_id)

        if existing is None:
            # First execution: assess, write the hypothesis + pending approval,
            # and announce the request — all before we pause.
            assessment = await _assess(deps, state)
            supporting = [e.evidence_id for e in state.get("evidence", [])]
            hypothesis_row = await repo.add_hypothesis(
                incident_id=incident_id,
                description=assessment.hypothesis,
                confidence=assessment.confidence,
                supporting_evidence=supporting,
            )
            await emit(
                session,
                build_event(
                    EventType.HYPOTHESIS_GENERATED,
                    tenant_id=deps.tenant_id,
                    correlation_id=correlation_id,
                    aggregate_type="hypothesis",
                    aggregate_id=hypothesis_row.id,
                    payload={
                        "hypothesis_id": str(hypothesis_row.id),
                        "incident_id": str(incident_id),
                        "confidence": assessment.confidence,
                    },
                    actor="risk-agent",
                ),
                deps.registry,
            )
            approval = await repo.add_approval(
                incident_id=incident_id,
                proposed_action={
                    "action_type": assessment.action_type,
                    "action_input": assessment.action_input,
                },
                reason=assessment.reason,
                expected_impact=assessment.expected_impact,
                risk_score=assessment.risk_score,
                rollback_plan=assessment.rollback_plan,
                verification={"checks": [c.model_dump() for c in assessment.verification]},
            )
            await emit(
                session,
                build_event(
                    EventType.APPROVAL_REQUESTED,
                    tenant_id=deps.tenant_id,
                    correlation_id=correlation_id,
                    aggregate_type="approval",
                    aggregate_id=approval.id,
                    payload={
                        "approval_id": str(approval.id),
                        "incident_id": str(incident_id),
                        "risk_score": assessment.risk_score,
                    },
                    actor="risk-agent",
                ),
                deps.registry,
            )
        else:
            approval = existing

        payload = _interrupt_payload(approval)
        approval_id: UUID = approval.id

    # Pause for the human. First pass: raises to suspend the graph (the writes
    # above are already committed). Resume pass: returns the decision.
    decision_raw = interrupt(payload)
    decision = decision_raw if isinstance(decision_raw, dict) else {"decision": str(decision_raw)}
    verdict = str(decision.get("decision", "rejected"))
    decided_by = str(decision.get("decided_by", "operator"))
    notes = decision.get("notes")

    async with deps.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, deps.tenant_id)
        await repo.decide_approval(
            approval_id=approval_id, decision=verdict, decided_by=decided_by, notes=notes
        )
        approval_row = await repo.get_approval(approval_id)
        assert approval_row is not None
        proposed_action = ProposedAction.model_validate(approval_row.proposed_action)
        hyp_row = await repo.latest_hypothesis(incident_id)
        event_type = (
            EventType.APPROVAL_GRANTED if verdict == "approved" else EventType.APPROVAL_REJECTED
        )
        event_payload: dict[str, Any] = {
            "approval_id": str(approval_id),
            "incident_id": str(incident_id),
            "decided_by": decided_by,
        }
        if event_type is EventType.APPROVAL_REJECTED:
            event_payload["notes"] = notes
        await emit(
            session,
            build_event(
                event_type,
                tenant_id=deps.tenant_id,
                correlation_id=correlation_id,
                aggregate_type="approval",
                aggregate_id=approval_id,
                payload=event_payload,
                actor=decided_by,
            ),
            deps.registry,
        )

    hypothesis = (
        Hypothesis(
            hypothesis_id=hyp_row.id,
            description=hyp_row.description,
            confidence=float(hyp_row.confidence),
        )
        if hyp_row is not None
        else None
    )
    return {
        "hypothesis": hypothesis,
        "proposed_action": proposed_action,
        "approval": ApprovalDecision(
            approval_id=approval_id,
            decision="approved" if verdict == "approved" else "rejected",
            decided_by=decided_by,
            notes=notes,
        ),
    }
