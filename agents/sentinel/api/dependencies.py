"""FastAPI dependencies: operator authentication + RBAC, the runtime, a scoped repo."""

import logging
import secrets
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from sentinel.api.auth import OidcUnavailable, OidcValidator, Principal, Role, TokenInvalid
from sentinel.api.runtime import IncidentRuntime
from sentinel.config import Settings
from sentinel.db.repository import TenantScopedRepository, tenant_scoped

log = logging.getLogger(__name__)


def get_oidc_validator(request: Request) -> OidcValidator | None:
    validator: OidcValidator | None = request.app.state.oidc_validator
    return validator


async def authenticated_principal(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> Principal:
    """Validate the ``Authorization: Bearer <token>`` OIDC token and return the
    authenticated principal (ADR 0017 §1). Fails closed: no validator configured
    → 503; missing/invalid token → 401. Authorization (role) is a separate step
    (:func:`require_viewer` / ``require_operator`` / ``require_admin``)."""
    validator = get_oidc_validator(request)
    if validator is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "OIDC auth is not configured")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return await validator.principal(token)
    except OidcUnavailable as exc:
        log.warning("OIDC discovery or signing keys unavailable: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "OIDC discovery or signing keys unavailable"
        ) from exc
    except TokenInvalid as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


def _check_role(principal: Principal, min_role: Role) -> Principal:
    if principal.role is None or principal.role < min_role:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires the '{min_role.name}' role")
    return principal


async def require_viewer(
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> Principal:
    return _check_role(principal, Role.viewer)


async def require_operator(
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> Principal:
    return _check_role(principal, Role.operator)


async def require_admin(
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> Principal:
    return _check_role(principal, Role.admin)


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
    """A tenant-scoped repository over a read transaction that binds
    ``app.tenant_id`` for row-level security (ADR 0017); the transaction commits
    nothing on a read path."""
    async with tenant_scoped(runtime.session_factory, runtime.tenant_id) as (_session, repo):
        yield repo


ViewerDep = Annotated[Principal, Depends(require_viewer)]
OperatorDep = Annotated[Principal, Depends(require_operator)]
AdminDep = Annotated[Principal, Depends(require_admin)]
RuntimeDep = Annotated[IncidentRuntime, Depends(get_runtime)]
RepoDep = Annotated[TenantScopedRepository, Depends(get_repo)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
