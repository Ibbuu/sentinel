"""Single hardcoded tenant for Phase 1 (ADR 0004 §1).

Every persisted row carries ``tenant_id`` from day one so that the future
SaaS multi-tenant expansion is a code change, not a data migration. Under
SHIC (ADR 0015) there is exactly one tenant per deployment, seeded by the
``0001_phase1_core`` migration. ``config.Settings.tenant_id`` defaults to
this constant (Helm overrides it via ``SENTINEL_TENANT_ID``, ADR 0017 §4),
and the repository layer scopes every query by the tenant id it is
constructed with — enforced at the database by row-level security from
migration 0006 onward.
"""

from uuid import UUID

# The one tenant that exists in Phase 1. Kept in sync with the seed row in
# the migration (docs/phase-1/design.md §6.3) — if this value ever changes,
# the seed INSERT must change with it.
DEFAULT_TENANT_ID: UUID = UUID("00000000-0000-0000-0000-000000000001")
