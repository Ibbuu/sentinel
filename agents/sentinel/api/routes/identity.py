"""Authenticated operator identity for client diagnostics."""

from fastapi import APIRouter
from pydantic import BaseModel

from sentinel.api.dependencies import ViewerDep

router = APIRouter(tags=["identity"])


class IdentityOut(BaseModel):
    subject: str
    role: str


@router.get("/me", response_model=IdentityOut)
async def me(principal: ViewerDep) -> IdentityOut:
    assert principal.role is not None
    return IdentityOut(subject=principal.sub, role=principal.role.name)
