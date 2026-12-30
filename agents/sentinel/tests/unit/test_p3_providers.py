import pytest

from sentinel.p3.models import CapabilityRequest
from sentinel.p3.registry import P3CapabilityRegistry


@pytest.mark.asyncio
async def test_gitops_draft_is_never_apply_or_commit() -> None:
    registry = P3CapabilityRegistry()
    draft = await registry.dry_run(
        CapabilityRequest(
            capability="gitops",
            incident_id="00000000-0000-0000-0000-000000000010",
            service="cartservice",
            namespace="online-boutique",
            evidence_ids=("evidence-1",),
        )
    )
    assert draft.mode == "draft_only"
    assert "do not commit or merge" in draft.summary.lower()
    assert draft.rollback
    assert draft.verification


@pytest.mark.asyncio
async def test_terraform_remains_dry_run() -> None:
    registry = P3CapabilityRegistry()
    draft = await registry.dry_run(
        CapabilityRequest(
            capability="terraform",
            incident_id="00000000-0000-0000-0000-000000000010",
            service="checkout",
        )
    )
    assert draft.mode == "dry_run"
    assert "do not apply" in draft.summary.lower()


@pytest.mark.asyncio
async def test_database_is_recommendation_only() -> None:
    registry = P3CapabilityRegistry()
    draft = await registry.dry_run(
        CapabilityRequest(
            capability="database",
            incident_id="00000000-0000-0000-0000-000000000010",
            service="postgres",
        )
    )
    assert draft.mode == "recommendation"
    assert "do not execute sql writes" in draft.summary.lower()


def test_unknown_p3_capability_fails_closed() -> None:
    registry = P3CapabilityRegistry()
    with pytest.raises(ValueError, match="unknown"):
        registry.provider("aws")


@pytest.mark.parametrize(
    ("capability", "allowed_mode"),
    [
        ("gitops", "draft_only"),
        ("terraform", "dry_run"),
        ("database", "recommendation"),
    ],
)
def test_p3_policy_never_permits_mutation(capability: str, allowed_mode: str) -> None:
    registry = P3CapabilityRegistry()
    policy = registry.policy(capability)
    assert policy.allowed_modes == (allowed_mode,)
    assert policy.writes_permitted is False
    assert policy.merge_permitted is False
    assert policy.apply_permitted is False
    assert policy.sql_writes_permitted is False


@pytest.mark.parametrize("capability", ["gitops", "terraform", "database", "aws"])
def test_p3_unknown_policy_fails_closed(capability: str) -> None:
    registry = P3CapabilityRegistry()
    if capability == "aws":
        with pytest.raises(ValueError, match="unknown"):
            registry.policy(capability)
    else:
        assert registry.policy(capability).writes_permitted is False
