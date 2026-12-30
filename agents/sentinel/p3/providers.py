"""Read-only and draft-only P3 provider interfaces."""

from dataclasses import dataclass
from typing import Protocol

from sentinel.p3.models import CapabilityRequest, DraftAction


@dataclass(frozen=True)
class ProviderResult:
    available: bool
    detail: str


class P3Provider(Protocol):
    async def health(self) -> ProviderResult: ...

    async def dry_run(self, request: CapabilityRequest) -> DraftAction: ...


class GitOpsProvider:
    async def health(self) -> ProviderResult:
        return ProviderResult(available=True, detail="draft-only GitOps provider")

    async def dry_run(self, request: CapabilityRequest) -> DraftAction:
        namespace = request.namespace or "unspecified"
        return DraftAction(
            capability="gitops",
            mode="draft_only",
            summary=(
                f"Draft a GitOps change for {request.service} in {namespace}; "
                "do not commit or merge."
            ),
            files=("deployment.yaml", "kustomization.yaml"),
            rollback="Restore the previous manifest commit and reconcile the namespace.",
            verification=(
                "Review the PR diff",
                "Run policy checks",
                "Verify the service after human merge",
            ),
        )


class TerraformProvider:
    async def health(self) -> ProviderResult:
        return ProviderResult(available=True, detail="read-only Terraform provider")

    async def dry_run(self, request: CapabilityRequest) -> DraftAction:
        return DraftAction(
            capability="terraform",
            mode="dry_run",
            summary=f"Produce a Terraform plan for {request.service}; do not apply.",
            files=("terraform/*.tf",),
            rollback="No apply is permitted; retain the current state and plan artifact.",
            verification=(
                "Review the plan",
                "Run policy and cost checks",
                "Require human approval before apply",
            ),
        )


class DatabaseProvider:
    async def health(self) -> ProviderResult:
        return ProviderResult(available=True, detail="read-only Database provider")

    async def dry_run(self, request: CapabilityRequest) -> DraftAction:
        return DraftAction(
            capability="database",
            mode="recommendation",
            summary=f"Investigate database evidence for {request.service}; do not execute SQL writes.",
            rollback="No write is permitted; restore or rollback requires separate authorization.",
            verification=(
                "Review query metrics",
                "Review locking and replication evidence",
                "Require human approval for any future write",
            ),
        )
