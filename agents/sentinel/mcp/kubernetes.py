"""Client for the Kubernetes MCP servers (ADR 0003).

One :class:`KubernetesMCPClient` per server URL. The read-only client and the
write client are separate objects built from separate URLs — the read-only
client has no field pointing at the write server, and
:class:`~sentinel.graph.deps.ReadOnlyNodeDeps` only ever holds the read-only
one. That is the type-level half of "read-only by default"; the server's
``--read-only`` flag and its ServiceAccount RBAC are the runtime halves.

``langchain-mcp-adapters`` is imported lazily inside :meth:`get_tools`, so
this module imports without it and unit tests that inject fake clients never
touch the real MCP stack. The MCP endpoint is the server's streamable-HTTP
``/mcp`` path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langchain_mcp_adapters.client import MultiServerMCPClient


class KubernetesMCPClient:
    def __init__(self, base_url: str, *, name: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._name = name
        self._client: MultiServerMCPClient | None = None

    @property
    def endpoint(self) -> str:
        """The streamable-HTTP MCP endpoint the adapter connects to."""
        return f"{self._base_url}/mcp"

    async def get_tools(self) -> list[BaseTool]:
        """The langchain tools this server exposes. For the read-only server,
        the server itself only registers read tools (``--read-only``)."""
        if self._client is None:
            from langchain_mcp_adapters.client import MultiServerMCPClient

            self._client = MultiServerMCPClient(
                {self._name: {"url": self.endpoint, "transport": "streamable_http"}}
            )
        return await self._client.get_tools(server_name=self._name)
