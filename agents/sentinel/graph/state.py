"""The LangGraph incident state (design §3.1).

``IncidentState`` is the graph's single source of control-flow truth. The
referenced models carry *pointers* — ids and small scalars — not blobs; the
row each id points at lives in Postgres and is the source of truth. This
keeps checkpointer state lean.

Shipped in chunk 2 as shared vocabulary before the nodes that populate it
(chunks 3–4) are written.
"""

from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field


class TriggerRef(BaseModel):
    kind: Literal["alert", "manual"]
    payload: dict[str, Any] = Field(default_factory=dict)


class Plan(BaseModel):
    plan_id: UUID
    steps: list[str]


class EvidenceRef(BaseModel):
    evidence_id: UUID
    source: str
    tool_name: str


class Hypothesis(BaseModel):
    hypothesis_id: UUID
    description: str
    confidence: float


class ProposedAction(BaseModel):
    action_type: str
    action_input: dict[str, Any] = Field(default_factory=dict)
    # The human-actionable recommendation carried alongside the action so it
    # survives the interrupt/resume (recovered from the approval row on resume).
    recommendation: str | None = None


class ApprovalDecision(BaseModel):
    approval_id: UUID
    decision: Literal["approved", "rejected"]
    decided_by: str
    notes: str | None = None


class RemediationResult(BaseModel):
    remediation_id: UUID
    status: str


class CriticReview(BaseModel):
    verdict: Literal["accept", "revise", "escalate"]
    issues: list[str] = Field(default_factory=list)


class CorrelationResult(BaseModel):
    correlation_id: UUID
    service: str
    namespace: str
    findings: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class VerificationResult(BaseModel):
    verification_id: UUID
    outcome: str


class IncidentState(TypedDict):
    """The graph state (design §3.1). A ``TypedDict`` — each key is a
    LangGraph channel; nodes return partial updates and the ``messages``
    channel uses the ``add_messages`` reducer. The value types are the
    pydantic pointer models above."""

    tenant_id: UUID
    incident_id: UUID
    correlation_id: UUID

    # Populated by the trigger (Alertmanager or manual).
    trigger: TriggerRef

    # Populated by nodes as they run.
    plan: Plan | None
    evidence: list[EvidenceRef]
    hypothesis: Hypothesis | None
    proposed_action: ProposedAction | None
    approval: ApprovalDecision | None
    remediation_result: RemediationResult | None
    verification_result: VerificationResult | None

    # The risk agent's human-actionable recommended approach — always set once
    # risk has run, whether or not it also proposes an automated action (ADR 0012).
    recommendation: str | None
    # Independent post-risk critique; does not replace the hard grounding guards.
    critic: CriticReview | None
    correlation: CorrelationResult | None
    # How many remediation attempts have been executed. The graph loops
    # risk→automation→verification up to a cap, then escalates (ADR 0012).
    remediation_attempts: int
    # Older checkpoints may reach the disabled automation node.
    remediation_policy_blocked: bool
    # The agent found the service already healthy (a transient/false alarm) — the
    # incident is resolved with no action, so the sink closes rather than
    # escalates (ADR 0012).
    resolved: bool

    # LLM message history.
    messages: Annotated[list[AnyMessage], add_messages]


def new_incident_state(
    *,
    tenant_id: UUID,
    incident_id: UUID,
    correlation_id: UUID,
    trigger: TriggerRef,
) -> IncidentState:
    """The initial graph state for a freshly-ingested incident — every channel
    at its empty starting value. The ``incidents`` row must already exist
    (the ingest service creates it before starting the run)."""
    return IncidentState(
        tenant_id=tenant_id,
        incident_id=incident_id,
        correlation_id=correlation_id,
        trigger=trigger,
        plan=None,
        evidence=[],
        hypothesis=None,
        proposed_action=None,
        approval=None,
        remediation_result=None,
        verification_result=None,
        recommendation=None,
        critic=None,
        correlation=None,
        remediation_attempts=0,
        remediation_policy_blocked=False,
        resolved=False,
        messages=[],
    )
