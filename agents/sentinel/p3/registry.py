"""P3 capability registry and provider selection."""

from sentinel.p3.models import CapabilityRequest, DraftAction, P3ActionPolicy
from sentinel.p3.providers import (
    DatabaseProvider,
    GitOpsProvider,
    P3Provider,
    TerraformProvider,
)


class P3CapabilityRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, P3Provider] = {
            "gitops": GitOpsProvider(),
            "terraform": TerraformProvider(),
            "database": DatabaseProvider(),
        }

    def provider(self, capability: str) -> P3Provider:
        provider = self._providers.get(capability)
        if provider is None:
            raise ValueError(f"unknown P3 capability: {capability}")
        return provider

    async def dry_run(self, request: CapabilityRequest) -> DraftAction:
        provider = self.provider(request.capability)
        health = await provider.health()
        if not health.available:
            raise RuntimeError(f"P3 capability unavailable: {health.detail}")
        return await provider.dry_run(request)

    def policy(self, capability: str) -> P3ActionPolicy:
        if capability == "gitops":
            return P3ActionPolicy(
                capability="gitops",
                allowed_modes=("draft_only",),
                writes_permitted=False,
                merge_permitted=False,
            )
        if capability == "terraform":
            return P3ActionPolicy(
                capability="terraform",
                allowed_modes=("dry_run",),
                writes_permitted=False,
                apply_permitted=False,
            )
        if capability == "database":
            return P3ActionPolicy(
                capability="database",
                allowed_modes=("recommendation",),
                sql_writes_permitted=False,
            )
        raise ValueError(f"unknown P3 capability: {capability}")
