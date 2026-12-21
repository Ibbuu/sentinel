"""Operator-visible write gate and admin reconciliation controls."""

from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, status

from sentinel.api.dependencies import AdminDep, RuntimeDep
from sentinel.api.schemas import ConfirmResumeRequest
from sentinel.db.repository import WriteGateConflict, tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit

router = APIRouter(prefix="/write-gate", tags=["write-gate"])


@router.get("")
async def status_of_gate(runtime: RuntimeDep) -> dict[str, Any]:
    async with tenant_scoped(runtime.session_factory, runtime.tenant_id) as (_session, repo):
        gate = await repo.read_write_gate()
        unresolved = await repo.unresolved_remediations()
        return {
            "paused": gate.paused if gate else True,
            "reason": gate.reason if gate else "gate not initialized",
            "changed_by": gate.changed_by if gate else None,
            "changed_at": gate.changed_at if gate else None,
            "unresolved": [
                {
                    "id": item.id,
                    "incident_id": item.incident_id,
                    "approval_id": item.approval_id,
                    "status": item.status,
                    "action_type": item.action_type,
                    "error_message": item.error_message,
                }
                for item in unresolved
            ],
        }


async def _change_gate(
    runtime: RuntimeDep, *, paused: bool, actor: str, reason: str
) -> dict[str, bool]:
    async with tenant_scoped(runtime.session_factory, runtime.tenant_id) as (session, repo):
        if paused:
            await repo.pause_writes(actor=actor, reason=reason)
        else:
            try:
                await repo.unpause_writes(actor=actor, reason=reason)
            except WriteGateConflict as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        await emit(
            session,
            build_event(
                EventType.WRITE_GATE_CHANGED,
                tenant_id=runtime.tenant_id,
                correlation_id=uuid4(),
                aggregate_type="tenant",
                aggregate_id=runtime.tenant_id,
                payload={"paused": paused, "reason": reason},
                actor=actor,
            ),
            runtime.registry,
        )
    return {"paused": paused}


@router.post("/pause")
async def pause(
    body: ConfirmResumeRequest, runtime: RuntimeDep, admin: AdminDep
) -> dict[str, bool]:
    return await _change_gate(runtime, paused=True, actor=admin.identity, reason=body.justification)


@router.post("/unpause")
async def unpause(
    body: ConfirmResumeRequest, runtime: RuntimeDep, admin: AdminDep
) -> dict[str, bool]:
    return await _change_gate(
        runtime, paused=False, actor=admin.identity, reason=body.justification
    )


@router.post("/remediations/{remediation_id}/reconcile")
async def reconcile(
    remediation_id: UUID, body: ConfirmResumeRequest, runtime: RuntimeDep, admin: AdminDep
) -> dict[str, str]:
    async with tenant_scoped(runtime.session_factory, runtime.tenant_id) as (session, repo):
        try:
            reconciled = await repo.reconcile_remediation(
                remediation_id, actor=admin.identity, reason=body.justification
            )
        except WriteGateConflict as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        if not reconciled:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "remediation is not awaiting reconciliation"
            )
        await emit(
            session,
            build_event(
                EventType.REMEDIATION_RECONCILED,
                tenant_id=runtime.tenant_id,
                correlation_id=uuid4(),
                aggregate_type="remediation",
                aggregate_id=remediation_id,
                payload={"remediation_id": str(remediation_id), "reason": body.justification},
                actor=admin.identity,
            ),
            runtime.registry,
        )
    return {"status": "reconciled"}
