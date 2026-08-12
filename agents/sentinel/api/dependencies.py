"""FastAPI dependencies: operator identity, the runtime, and a scoped repo."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, Request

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
