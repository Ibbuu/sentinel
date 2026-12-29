"""Node dependencies, injected when the graph is built.

Split by capability so the "read-only by default" boundary (ADR 0003) is a
type, not a convention: :class:`ReadOnlyNodeDeps` has the read-only
Kubernetes client and *no field* for the write client, so a read-only node
literally cannot reach it. :class:`WriteNodeDeps` adds the write client and
is given only to the Automation node (chunk 4).

Nodes are bound to their deps with ``functools.partial`` in the builder;
tests pass fakes (a fake chat model, a fake MCP client).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.events.registry import SubscriberRegistry

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

    from sentinel.events.retention import Archiver
    from sentinel.llm_rate_limit import LLMRateLimiter
    from sentinel.mcp.kubernetes import KubernetesMCPClient


# kw_only so the optional ``archiver`` on the base doesn't force ordering
# constraints on WriteNodeDeps' required ``k8s_write`` — and all call sites
# construct these with keyword arguments anyway.
@dataclass(kw_only=True)
class ReadOnlyNodeDeps:
    """Dependencies for read-only nodes (supervisor, planner, kubernetes,
    verification, RCA sink). No write client — that absence is the point.

    ``archiver`` is optional so chunk-3 nodes construct deps without it; the
    RCA sink (chunk 4) requires it to write the report to S3."""

    session_factory: async_sessionmaker[AsyncSession]
    registry: SubscriberRegistry
    tenant_id: UUID
    chat_model: BaseChatModel
    k8s_readonly: KubernetesMCPClient
    archiver: Archiver | None = None
    llm_rate_limiter: LLMRateLimiter | None = None
    node_models: dict[Literal["planner", "kubernetes", "risk", "rca"], BaseChatModel] = field(
        default_factory=dict
    )

    def model_for(self, node: Literal["planner", "kubernetes", "risk", "rca"]) -> BaseChatModel:
        return self.node_models.get(node, self.chat_model)


@dataclass(kw_only=True)
class WriteNodeDeps(ReadOnlyNodeDeps):
    """Dependencies for the Automation node — adds the write-scoped client."""

    k8s_write: KubernetesMCPClient
