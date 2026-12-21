"""Request/response models for the Phase 1 API (design §7, ADR 0006 contract).

Response models set ``from_attributes`` so they validate straight off ORM
rows. They expose the operator-facing fields; ids and timestamps round-trip as
strings/ISO-8601 via pydantic's JSON encoding.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- requests --------------------------------------------------------------


class DecideRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    notes: str | None = None


class ConfirmResumeRequest(BaseModel):
    justification: str = Field(min_length=1)

    @field_validator("justification")
    @classmethod
    def justification_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("justification must not be blank")
        return value


class ManualReportRequest(BaseModel):
    description: str
    severity: str
    suspected_service: str | None = None
    suspected_namespace: str | None = None
    tags: list[str] = Field(default_factory=list)


class AttachmentRequest(BaseModel):
    filename: str
    content_type: str
    size_bytes: int


# --- responses -------------------------------------------------------------


class IngestResponse(BaseModel):
    incident_id: UUID
    deduped: bool


class IncidentOut(_ORMModel):
    id: UUID
    status: str
    alert_source: str
    reported_by: str | None
    fingerprint: str | None
    opened_at: datetime
    closed_at: datetime | None


class PlanOut(_ORMModel):
    id: UUID
    steps: dict[str, Any]
    created_at: datetime


class EvidenceOut(_ORMModel):
    id: UUID
    source: str
    tool_name: str
    payload: dict[str, Any]
    collected_at: datetime


class HypothesisOut(_ORMModel):
    id: UUID
    description: str
    confidence: Decimal
    created_at: datetime


class ApprovalOut(_ORMModel):
    id: UUID
    incident_id: UUID
    proposed_action: dict[str, Any]
    reason: str
    expected_impact: str
    risk_score: Decimal
    rollback_plan: str
    verification: dict[str, Any]
    requested_at: datetime
    decision: str | None
    decided_by: str | None
    decision_notes: str | None
    resumeable: bool
    decision_request: dict[str, Any] | None
    decision_submitted_at: datetime | None
    resume_dispatch: str | None
    resume_confirmed_by: str | None
    resume_confirmation: str | None
    resume_confirmed_at: datetime | None


class RemediationOut(_ORMModel):
    id: UUID
    action_type: str
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    reconciled_by: str | None
    reconciliation: str | None
    reconciled_at: datetime | None


class VerificationOut(_ORMModel):
    id: UUID
    outcome: str
    checks_run: dict[str, Any]
    verified_at: datetime


class IncidentDetail(BaseModel):
    incident: IncidentOut
    plans: list[PlanOut]
    evidence: list[EvidenceOut]
    hypotheses: list[HypothesisOut]
    approvals: list[ApprovalOut]
    remediations: list[RemediationOut]
    verifications: list[VerificationOut]


class ApprovalDetail(BaseModel):
    approval: ApprovalOut
    incident: IncidentOut
    hypotheses: list[HypothesisOut]
    recent_evidence: list[EvidenceOut]


class AttachmentResponse(BaseModel):
    attachment_id: UUID
    s3_key: str
    upload_url: str
