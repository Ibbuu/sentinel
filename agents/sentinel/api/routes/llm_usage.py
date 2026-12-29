"""Authenticated observed monthly model usage."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException

from sentinel.api.dependencies import RuntimeDep, SettingsDep
from sentinel.db.repository import tenant_scoped
from sentinel.llm_budget import budget_status

router = APIRouter(prefix="/llm-usage", tags=["llm-usage"])


@router.get("")
async def usage(runtime: RuntimeDep, settings: SettingsDep) -> dict[str, object]:
    if not settings.llm_budget_enabled:
        raise HTTPException(status_code=404, detail="LLM usage accounting is not enabled")
    async with tenant_scoped(runtime.session_factory, runtime.tenant_id) as (_, repo):
        snapshot = await repo.monthly_llm_usage(datetime.now(UTC))
    return budget_status(snapshot, settings)
