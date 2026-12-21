"""Liveness and readiness (design §7).

``/healthz`` is pure liveness — 200 whenever the process is up. ``/readyz``
is readiness: the startup resume-scan has completed and the database is
reachable. Kubernetes uses the split to keep a live-but-not-ready pod out of
rotation during the startup scan (design §8).
"""

from typing import Any

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request, response: Response) -> dict[str, Any]:
    ready = bool(getattr(request.app.state, "ready", False))
    db_ok = False
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is not None:
        try:
            async with runtime.session_factory() as session:
                await session.execute(text("SELECT 1"))
            db_ok = True
        except Exception:  # noqa: BLE001 — any DB error means not ready
            db_ok = False
    ready = ready and runtime is not None and runtime.serving
    if not (ready and db_ok):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"ready": ready and db_ok, "startup_scan_complete": ready, "database": db_ok}
