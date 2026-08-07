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

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.events.registry import SubscriberRegistry

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

    from sentinel.mcp.kubernetes import KubernetesMCPClient


@dataclass
class ReadOnlyNodeDeps:
    """Dependencies for read-only nodes (supervisor, planner, kubernetes,
    verification). No write client — that absence is the point."""

    session_factory: async_sessionmaker[AsyncSession]
    registry: SubscriberRegistry
    tenant_id: UUID
    chat_model: BaseChatModel
    k8s_readonly: KubernetesMCPClient


@dataclass
class WriteNodeDeps(ReadOnlyNodeDeps):
    """Dependencies for the Automation node — adds the write-scoped client."""

    k8s_write: KubernetesMCPClient
