"""FastAPI dependencies: operator identity, the runtime, and a scoped repo."""

import secrets
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from sentinel.api.runtime import IncidentRuntime
from sentinel.config import Settings
from sentinel.db.repository import TenantScopedRepository


async def operator(x_sentinel_operator: Annotated[str, Header()]) -> str:
    """Every non-health route requires ``X-Sentinel-Operator`` in Phase 1
    (design §7). FastAPI returns 422 if the header is absent. The value lands
    in ``decided_by`` / ``reported_by`` for audit — real OIDC is Phase 7."""
    return x_sentinel_operator


def get_runtime(request: Request) -> IncidentRuntime:
    runtime: IncidentRuntime = request.app.state.runtime
    return runtime


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def alert_webhook_auth(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> None:
    """Auth for the machine webhook routes (ADR 0008). Alertmanager sends
    ``Authorization: Bearer <token>`` (its ``httpConfig.authorization``); no
    operator header. Fail closed: if no token is configured, the ingress is
    shut (503) rather than open."""
    expected = get_app_settings(request).alert_webhook_token
    if not expected:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "alert webhook token not configured"
        )
    presented = authorization.removeprefix("Bearer ") if authorization else ""
    if not secrets.compare_digest(presented, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook token")


async def get_repo(
    runtime: Annotated[IncidentRuntime, Depends(get_runtime)],
) -> AsyncIterator[TenantScopedRepository]:
    """A tenant-scoped repository over a fresh read session (no commit)."""
    async with runtime.session_factory() as session:
        yield TenantScopedRepository(session, runtime.tenant_id)


OperatorDep = Annotated[str, Depends(operator)]
RuntimeDep = Annotated[IncidentRuntime, Depends(get_runtime)]
RepoDep = Annotated[TenantScopedRepository, Depends(get_repo)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
