"""Alertmanager webhook receiver (design §7, ADR 0007).

Accepts the standard Alertmanager webhook envelope (``{"alerts": [...]}``),
ingests each firing alert (dedup per ADR 0007), and returns 202 — the graph
runs proceed in the background. Resolved alerts are ignored in Phase 1.
"""

from typing import Any

from fastapi import APIRouter, Request, status

from sentinel.api.dependencies import OperatorDep, RuntimeDep

router = APIRouter(tags=["alerts"])


@router.post("/alerts/alertmanager", status_code=status.HTTP_202_ACCEPTED)
async def alertmanager(
    request: Request, runtime: RuntimeDep, _operator: OperatorDep
) -> dict[str, Any]:
    body = await request.json()
    alerts = body.get("alerts", []) if isinstance(body, dict) else []
    results = await runtime.ingest_alertmanager(alerts)
    return {"ingested": [r.model_dump(mode="json") for r in results]}
