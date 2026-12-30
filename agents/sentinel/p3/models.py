"""Versioned P3 capability models; no side-effectful provider is implied."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CapabilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: Literal["gitops", "terraform", "database"]
    incident_id: str
    service: str = Field(min_length=1, max_length=128)
    namespace: str | None = Field(default=None, max_length=63)
    evidence_ids: tuple[str, ...] = Field(default_factory=tuple)


class DraftAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: Literal["gitops", "terraform", "database"]
    mode: Literal["dry_run", "draft_only", "recommendation"]
    summary: str = Field(min_length=1, max_length=4000)
    files: tuple[str, ...] = Field(default_factory=tuple)
    rollback: str = Field(min_length=1, max_length=4000)
    verification: tuple[str, ...] = Field(default_factory=tuple)


class P3ActionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: Literal["gitops", "terraform", "database"]
    allowed_modes: tuple[Literal["draft_only", "dry_run", "recommendation"], ...]
    writes_permitted: bool = False
    merge_permitted: bool = False
    apply_permitted: bool = False
    sql_writes_permitted: bool = False
