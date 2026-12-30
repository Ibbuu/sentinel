"""Concrete Phase 1 event types and their typed payloads (design §5).

The envelope (:mod:`sentinel.events.envelope`) is generic; this module is
the vocabulary. Each event type has a pydantic payload model, so
constructing an event validates its payload. Payloads carry *pointers*
(ids, small scalars) — never blobs. The row those ids point at is the
source of truth (design §3.1).

Use :func:`build_event` to construct a validated :class:`Event`.
"""

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from sentinel.events.envelope import Event


class EventType(StrEnum):
    """Every event type in the Phase 1 flow (design §5, ADR 0004)."""

    # Triggers
    ALERT_RECEIVED = "AlertReceived"
    INCIDENT_REPORTED_MANUALLY = "IncidentReportedManually"
    ATTACHMENT_REGISTERED = "AttachmentRegistered"
    # Lifecycle
    INCIDENT_CREATED = "IncidentCreated"
    PLAN_GENERATED = "PlanGenerated"
    EVIDENCE_COLLECTED = "EvidenceCollected"
    HYPOTHESIS_GENERATED = "HypothesisGenerated"
    APPROVAL_REQUESTED = "ApprovalRequested"
    APPROVAL_DECISION_SUBMITTED = "ApprovalDecisionSubmitted"
    APPROVAL_RESUME_CONFIRMED = "ApprovalResumeConfirmed"
    APPROVAL_GRANTED = "ApprovalGranted"
    APPROVAL_REJECTED = "ApprovalRejected"
    REMEDIATION_EXECUTED = "RemediationExecuted"
    VERIFICATION_SUCCEEDED = "VerificationSucceeded"
    VERIFICATION_FAILED = "VerificationFailed"
    RCA_GENERATED = "RCAGenerated"
    INCIDENT_CLOSED = "IncidentClosed"
    MEMORY_UPDATED = "MemoryUpdated"
    CRITIC_REVIEWED = "CriticReviewed"
    METRIC_SNAPSHOT_QUERY_COMPLETED = "MetricSnapshotQueryCompleted"
    LOG_WINDOW_QUERY_COMPLETED = "LogWindowQueryCompleted"
    CORRELATION_COMPLETED = "CorrelationCompleted"
    WRITE_GATE_CHANGED = "WriteGateChanged"
    REMEDIATION_RECONCILED = "RemediationReconciled"


# --- Payload models --------------------------------------------------------


class AlertReceivedPayload(BaseModel):
    alertname: str
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}


class IncidentReportedManuallyPayload(BaseModel):
    description: str
    severity: str
    suspected_service: str | None = None
    suspected_namespace: str | None = None
    tags: list[str] = []
    reported_by: str


class IncidentCreatedPayload(BaseModel):
    incident_id: UUID
    alert_source: str


class AttachmentRegisteredPayload(BaseModel):
    attachment_id: UUID
    incident_id: UUID
    filename: str
    content_type: str
    size_bytes: int


class PlanGeneratedPayload(BaseModel):
    plan_id: UUID
    incident_id: UUID
    step_count: int


class EvidenceCollectedPayload(BaseModel):
    evidence_id: UUID
    incident_id: UUID
    source: str
    tool_name: str


class HypothesisGeneratedPayload(BaseModel):
    hypothesis_id: UUID
    incident_id: UUID
    confidence: float


class ApprovalRequestedPayload(BaseModel):
    approval_id: UUID
    incident_id: UUID
    risk_score: float


class ApprovalDecisionSubmittedPayload(BaseModel):
    approval_id: UUID
    incident_id: UUID
    decision: str
    notes: str | None = None


class ApprovalResumeConfirmedPayload(BaseModel):
    approval_id: UUID
    incident_id: UUID
    justification: str


class ApprovalGrantedPayload(BaseModel):
    approval_id: UUID
    incident_id: UUID
    decided_by: str


class ApprovalRejectedPayload(BaseModel):
    approval_id: UUID
    incident_id: UUID
    decided_by: str
    notes: str | None = None


class RemediationExecutedPayload(BaseModel):
    remediation_id: UUID
    incident_id: UUID
    action_type: str
    status: str


class VerificationSucceededPayload(BaseModel):
    verification_id: UUID
    incident_id: UUID


class VerificationFailedPayload(BaseModel):
    verification_id: UUID
    incident_id: UUID


class RCAGeneratedPayload(BaseModel):
    incident_id: UUID
    s3_key: str
    # The plain-text RCA is written to the events log as well as S3 (design
    # §4.7) — the event log is the audit trail, so the report lives there too.
    rca: str


class IncidentClosedPayload(BaseModel):
    incident_id: UUID
    status: str


class MemoryUpdatedPayload(BaseModel):
    incident_id: UUID


class CriticReviewedPayload(BaseModel):
    incident_id: UUID
    verdict: str
    issue_count: int


class MetricSnapshotQueryCompletedPayload(BaseModel):
    service: str
    namespace: str
    window: str


class LogWindowQueryCompletedPayload(BaseModel):
    service: str
    namespace: str
    window: str


class CorrelationCompletedPayload(BaseModel):
    incident_id: UUID
    service: str
    namespace: str
    finding_count: int
    confidence: float


class WriteGateChangedPayload(BaseModel):
    paused: bool
    reason: str


class RemediationReconciledPayload(BaseModel):
    remediation_id: UUID
    reason: str


#: Maps each event type to its payload model. Also the set of "known" event
#: types — building an event of an unknown type is a programming error.
PAYLOAD_MODELS: dict[EventType, type[BaseModel]] = {
    EventType.ALERT_RECEIVED: AlertReceivedPayload,
    EventType.INCIDENT_REPORTED_MANUALLY: IncidentReportedManuallyPayload,
    EventType.ATTACHMENT_REGISTERED: AttachmentRegisteredPayload,
    EventType.INCIDENT_CREATED: IncidentCreatedPayload,
    EventType.PLAN_GENERATED: PlanGeneratedPayload,
    EventType.EVIDENCE_COLLECTED: EvidenceCollectedPayload,
    EventType.HYPOTHESIS_GENERATED: HypothesisGeneratedPayload,
    EventType.APPROVAL_REQUESTED: ApprovalRequestedPayload,
    EventType.APPROVAL_DECISION_SUBMITTED: ApprovalDecisionSubmittedPayload,
    EventType.APPROVAL_RESUME_CONFIRMED: ApprovalResumeConfirmedPayload,
    EventType.APPROVAL_GRANTED: ApprovalGrantedPayload,
    EventType.APPROVAL_REJECTED: ApprovalRejectedPayload,
    EventType.REMEDIATION_EXECUTED: RemediationExecutedPayload,
    EventType.VERIFICATION_SUCCEEDED: VerificationSucceededPayload,
    EventType.VERIFICATION_FAILED: VerificationFailedPayload,
    EventType.RCA_GENERATED: RCAGeneratedPayload,
    EventType.INCIDENT_CLOSED: IncidentClosedPayload,
    EventType.MEMORY_UPDATED: MemoryUpdatedPayload,
    EventType.CRITIC_REVIEWED: CriticReviewedPayload,
    EventType.METRIC_SNAPSHOT_QUERY_COMPLETED: MetricSnapshotQueryCompletedPayload,
    EventType.LOG_WINDOW_QUERY_COMPLETED: LogWindowQueryCompletedPayload,
    EventType.CORRELATION_COMPLETED: CorrelationCompletedPayload,
    EventType.WRITE_GATE_CHANGED: WriteGateChangedPayload,
    EventType.REMEDIATION_RECONCILED: RemediationReconciledPayload,
}


def build_event(
    event_type: EventType,
    *,
    tenant_id: UUID,
    correlation_id: UUID,
    aggregate_type: str,
    aggregate_id: UUID,
    payload: BaseModel | dict[str, Any],
    actor: str | None = None,
    trace_id: str | None = None,
    event_version: int = 1,
) -> Event:
    """Build a validated :class:`Event`.

    ``payload`` is validated against the event type's registered payload
    model (whether passed as that model or a raw dict). ``actor`` and
    ``trace_id`` populate the envelope metadata.
    """

    model = PAYLOAD_MODELS[event_type]
    validated = payload if isinstance(payload, model) else model.model_validate(payload)

    metadata: dict[str, Any] = {}
    if actor is not None:
        metadata["actor"] = actor
    if trace_id is not None:
        metadata["trace_id"] = trace_id

    return Event(
        event_type=event_type.value,
        event_version=event_version,
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=validated.model_dump(mode="json"),
        metadata=metadata,
    )
