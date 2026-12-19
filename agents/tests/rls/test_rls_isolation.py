"""Row-level security isolation tests (ADR 0017 §6). Proves the migration-0006
policies actually isolate tenants — RLS without this is theater.

Strategy: a **structural** test parametrized over every tenant-scoped table
(fails if any table is missing ENABLE/FORCE RLS or the policy — so a new table
added without RLS breaks CI), plus **functional** proofs on ``incidents`` that
the policy actually isolates reads, enforces WITH CHECK on writes, and
fails-closed when no tenant is bound. All tables share the identical policy, so
functional coverage on one table plus structural coverage on all is a faithful
guarantee.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.db.engine import create_session_factory
from sentinel.db.repository import tenant_scoped

pytestmark = pytest.mark.rls

#: Every tenant-scoped table (kept in sync with migration 0006 + the TenantScoped
#: ORM models). If a new tenant-scoped table is added without RLS, the structural
#: test below fails for it.
TENANT_SCOPED_TABLES = [
    "incidents",
    "plans",
    "evidence",
    "hypotheses",
    "approvals",
    "remediations",
    "verifications",
    "events",
    "event_deliveries",
    "manual_reports",
    "manual_report_attachments",
]


async def test_rls_connection_is_non_superuser_table_owner(rls_engine: AsyncEngine) -> None:
    async with rls_engine.connect() as conn:
        role = (
            await conn.execute(
                text(
                    "SELECT r.rolsuper, r.rolbypassrls, c.relowner = r.oid AS owns_table "
                    "FROM pg_roles r JOIN pg_class c ON c.oid = 'public.incidents'::regclass "
                    "WHERE r.rolname = current_user"
                )
            )
        ).one()
    assert not role.rolsuper
    assert not role.rolbypassrls
    assert role.owns_table


@pytest.mark.parametrize("table", TENANT_SCOPED_TABLES)
async def test_table_has_forced_rls_and_isolation_policy(
    rls_engine: AsyncEngine, table: str
) -> None:
    async with rls_engine.connect() as conn:
        cls = (
            await conn.execute(
                text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = :t"),
                {"t": table},
            )
        ).one()
        assert cls.relrowsecurity, f"{table}: ROW LEVEL SECURITY not enabled"
        assert cls.relforcerowsecurity, (
            f"{table}: FORCE ROW LEVEL SECURITY not set — the table owner would bypass RLS"
        )
        policies = (
            await conn.execute(
                text(
                    "SELECT with_check FROM pg_policies "
                    "WHERE tablename = :t AND policyname = 'tenant_isolation'"
                ),
                {"t": table},
            )
        ).all()
        assert len(policies) == 1, f"{table}: tenant_isolation policy missing"
        assert policies[0].with_check is not None, (
            f"{table}: policy has no WITH CHECK — writes not tenant-isolated"
        )


async def _seed_tenants(engine: AsyncEngine, *tenant_ids: uuid.UUID) -> None:
    async with engine.begin() as conn:
        for i, tid in enumerate(tenant_ids):
            await conn.execute(
                text("INSERT INTO tenants (id, name) VALUES (:id, :n) ON CONFLICT DO NOTHING"),
                {"id": str(tid), "n": f"tenant-{i}"},
            )


async def _add_incident(session_factory, tenant_id: uuid.UUID):  # type: ignore[no-untyped-def]
    async with tenant_scoped(session_factory, tenant_id) as (_session, repo):
        return await repo.add_incident(
            correlation_id=uuid.uuid4(),
            status="investigating",
            alert_source="alertmanager",
            alert_payload={},
        )


async def test_read_isolation_holds_even_for_the_table_owner(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    inc_a = await _add_incident(sf, a)
    inc_b = await _add_incident(sf, b)

    # A RAW query with no app-level WHERE, run as the table OWNER but scoped to
    # tenant A, must return only A's row — proving both the policy and FORCE RLS.
    async with rls_engine.connect() as conn:
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(a)})
        ids = {str(r[0]) for r in (await conn.execute(text("SELECT id FROM incidents"))).fetchall()}
    assert str(inc_a.id) in ids
    assert str(inc_b.id) not in ids


async def test_with_check_blocks_writing_a_cross_tenant_row(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    inc_a = await _add_incident(sf, a)

    # Scoped to A, reassign A's incident to tenant B: USING allows seeing the row,
    # but WITH CHECK rejects the new (B-owned) version.
    with pytest.raises(DBAPIError):
        async with rls_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(a)})
            await conn.execute(
                text("UPDATE incidents SET tenant_id = :b WHERE id = :id"),
                {"b": str(b), "id": str(inc_a.id)},
            )


async def test_fail_closed_when_no_tenant_is_bound(rls_engine: AsyncEngine) -> None:
    a = uuid.uuid4()
    await _seed_tenants(rls_engine, a)
    sf = create_session_factory(rls_engine)
    await _add_incident(sf, a)

    # With app.tenant_id unset, the one-arg current_setting() in the policy raises,
    # so any tenant-scoped query fails loudly rather than leaking (ADR 0017 §5).
    with pytest.raises(DBAPIError):
        async with rls_engine.connect() as conn:
            (await conn.execute(text("SELECT id FROM incidents"))).fetchall()
