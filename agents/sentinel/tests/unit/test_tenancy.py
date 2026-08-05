"""Unit tests for sentinel.tenancy."""

from uuid import UUID

from sentinel.tenancy import DEFAULT_TENANT_ID


def test_default_tenant_id_is_the_seeded_uuid() -> None:
    assert isinstance(DEFAULT_TENANT_ID, UUID)
    # Must match the seed row in 0001_phase1_core.sql (design §6.3).
    assert str(DEFAULT_TENANT_ID) == "00000000-0000-0000-0000-000000000001"
