"""Incidents API (design §7, ADR 0006 §API contract).

Create a manual incident (which starts a graph run), list incidents, fetch one
with all its linked children, and mint a presigned S3 URL for an attachment.
"""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, status

from sentinel.api.dependencies import OperatorDep, RepoDep, RuntimeDep, SettingsDep
from sentinel.api.s3 import presigned_put_url
from sentinel.api.schemas import (
    ApprovalOut,
    AttachmentRequest,
    AttachmentResponse,
    EvidenceOut,
    HypothesisOut,
    IncidentDetail,
    IncidentOut,
    IngestResponse,
    ManualReportRequest,
    PlanOut,
    RemediationOut,
    VerificationOut,
)
from sentinel.db.repository import TenantScopedRepository

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=IngestResponse)
async def create_incident(
    body: ManualReportRequest, runtime: RuntimeDep, operator: OperatorDep
) -> IngestResponse:
    payload = {**body.model_dump(), "reported_by": operator}
    result = await runtime.ingest_manual(payload)
    return IngestResponse(incident_id=result.incident_id, deduped=result.deduped)


@router.get("", response_model=list[IncidentOut])
async def list_incidents(
    repo: RepoDep, status: str | None = None, reporter: str | None = None
) -> list[IncidentOut]:
    rows = await repo.list_incidents(status=status, reporter=reporter)
    return [IncidentOut.model_validate(row) for row in rows]


@router.get("/{incident_id}", response_model=IncidentDetail)
async def get_incident(incident_id: UUID, repo: RepoDep) -> IncidentDetail:
    incident = await repo.get_incident(incident_id)
    if incident is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
    return IncidentDetail(
        incident=IncidentOut.model_validate(incident),
        plans=[PlanOut.model_validate(p) for p in await repo.list_plans(incident_id)],
        evidence=[EvidenceOut.model_validate(e) for e in await repo.list_evidence(incident_id)],
        hypotheses=[
            HypothesisOut.model_validate(h) for h in await repo.list_hypotheses(incident_id)
        ],
        approvals=[ApprovalOut.model_validate(a) for a in await repo.list_approvals(incident_id)],
        remediations=[
            RemediationOut.model_validate(r) for r in await repo.list_remediations(incident_id)
        ],
        verifications=[
            VerificationOut.model_validate(v) for v in await repo.list_verifications(incident_id)
        ],
    )


@router.post("/{incident_id}/attachments", response_model=AttachmentResponse)
async def create_attachment(
    incident_id: UUID,
    body: AttachmentRequest,
    runtime: RuntimeDep,
    settings: SettingsDep,
    _operator: OperatorDep,
) -> AttachmentResponse:
    async with runtime.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, runtime.tenant_id)
        report = await repo.get_manual_report(incident_id)
        if report is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "incident has no manual report to attach to"
            )
        attachment_id = uuid4()
        key = f"attachments/{runtime.tenant_id}/{incident_id}/{attachment_id}/{body.filename}"
        attachment = await repo.add_attachment(
            manual_report_id=report.id,
            filename=body.filename,
            content_type=body.content_type,
            size_bytes=body.size_bytes,
            s3_key=key,
        )
        result_id = attachment.id

    upload_url = presigned_put_url(
        bucket=settings.s3_bucket,
        key=key,
        region=settings.aws_region,
        content_type=body.content_type,
    )
    return AttachmentResponse(attachment_id=result_id, s3_key=key, upload_url=upload_url)
