"""Approvals API (design §7, ADR 0006 §API contract).

List pending approvals, fetch one with incident context, and decide — which
resumes the paused graph and returns 202 (the risk node writes the decision on
the resume pass, ADR 0006 amendment).
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from sentinel.api.dependencies import OperatorDep, RepoDep, RuntimeDep
from sentinel.api.runtime import ApprovalAlreadyDecided, ApprovalNotFound
from sentinel.api.schemas import (
    ApprovalDetail,
    ApprovalOut,
    DecideRequest,
    EvidenceOut,
    HypothesisOut,
    IncidentOut,
)

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("", response_model=list[ApprovalOut])
async def list_pending(repo: RepoDep, incident: UUID | None = None) -> list[ApprovalOut]:
    rows = await repo.list_pending_approvals(incident_id=incident)
    return [ApprovalOut.model_validate(row) for row in rows]


@router.get("/{approval_id}", response_model=ApprovalDetail)
async def get_approval(approval_id: UUID, repo: RepoDep) -> ApprovalDetail:
    approval = await repo.get_approval(approval_id)
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval not found")
    incident = await repo.get_incident(approval.incident_id)
    if incident is None:  # pragma: no cover — an approval always has an incident
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
    evidence = await repo.list_evidence(approval.incident_id)
    hypothesis = await repo.latest_hypothesis(approval.incident_id)
    return ApprovalDetail(
        approval=ApprovalOut.model_validate(approval),
        incident=IncidentOut.model_validate(incident),
        hypotheses=([HypothesisOut.model_validate(hypothesis)] if hypothesis is not None else []),
        recent_evidence=[EvidenceOut.model_validate(e) for e in evidence[:10]],
    )


@router.post("/{approval_id}/decide", status_code=status.HTTP_202_ACCEPTED)
async def decide(
    approval_id: UUID, body: DecideRequest, runtime: RuntimeDep, operator: OperatorDep
) -> dict[str, str]:
    try:
        incident_id = await runtime.decide(
            approval_id, decision=body.decision, decided_by=operator.identity, notes=body.notes
        )
    except ApprovalNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval not found") from None
    except ApprovalAlreadyDecided:
        raise HTTPException(status.HTTP_409_CONFLICT, "approval already decided") from None
    return {"status": "resuming", "incident_id": str(incident_id)}
