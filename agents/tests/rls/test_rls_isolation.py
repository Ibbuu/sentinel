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
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.audit.record import AuditAction
from sentinel.db.engine import create_session_factory
from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import AuditLedgerConflict, LLMUsageConflict, tenant_scoped
from sentinel.ha.fencing import StaleLeadership, create_fenced_session_factory, fence_transaction
from sentinel.ha.leadership import PostgresLeadership
from sentinel.ha.token import LeadershipToken

pytestmark = pytest.mark.rls

#: Every tenant-scoped table (kept in sync with migration 0006 + the TenantScoped
#: ORM models). If a new tenant-scoped table is added without RLS, the structural
#: test below fails for it.
TENANT_SCOPED_TABLES = [
    "incidents",
    "leadership_epochs",
    "audit_streams",
    "audit_records",
    "audit_retention",
    "audit_archives",
    "llm_usage",
    "llm_rate_locks",
    "llm_rate_permits",
    "write_gates",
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


async def test_audit_streams_are_isolated_between_tenants(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    factory = create_session_factory(rls_engine)
    event_id = uuid.uuid4()
    checkpoints = []
    for tenant in (a, b):
        async with tenant_scoped(factory, tenant) as (session, repo):
            await repo.initialize_audit_stream(uuid.uuid4())
            await repo.append_audit_action(
                AuditAction(
                    event_id=event_id,
                    action="test.action",
                    actor="operator",
                    resource_type="incident",
                    resource_id=uuid.uuid4(),
                    outcome="recorded",
                    occurred_at=datetime.now(UTC),
                )
            )
            assert (
                await session.execute(text("SELECT count(*) FROM audit_streams"))
            ).scalar_one() == 1
            assert (
                await session.execute(text("SELECT count(*) FROM audit_records"))
            ).scalar_one() == 1
            assert (await repo.list_audit_records())[0].tenant_id == tenant
            checkpoint = await repo.next_audit_checkpoint()
            assert checkpoint is not None
            checkpoints.append(checkpoint)
    async with tenant_scoped(factory, a) as (_, repo):
        with pytest.raises(AuditLedgerConflict, match="stream mismatch"):
            await repo.acknowledge_audit_checkpoint(checkpoints[1])
        with pytest.raises(AuditLedgerConflict, match="external checkpoint"):
            await repo.reconcile_audit_checkpoint(checkpoints[1])
        assert (await repo.reconcile_audit_checkpoint(checkpoints[0])).records == 1
        await repo.acknowledge_audit_checkpoint(checkpoints[0])
    async with tenant_scoped(factory, b) as (_, repo):
        assert await repo.next_audit_checkpoint() == checkpoints[1]
    async with factory() as session:
        with pytest.raises(DBAPIError):
            await session.execute(text("SELECT * FROM audit_records"))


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


async def test_gate_and_reconciliation_are_tenant_isolated(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    async with tenant_scoped(sf, a) as (_session, repo):
        await repo.pause_writes(actor="admin-a", reason="investigation")
        incident = await repo.add_incident(
            correlation_id=uuid.uuid4(), status="open", alert_source="manual", alert_payload={}
        )
        approval = await repo.add_approval(
            incident_id=incident.id,
            proposed_action={},
            reason="test",
            expected_impact="test",
            risk_score=0.1,
            rollback_plan="test",
            verification={},
        )
        remediation = await repo.add_remediation(
            incident_id=incident.id,
            approval_id=approval.id,
            action_type="restart",
            action_input={},
            action_output={"error": "unknown"},
            status="unknown",
        )
        remediation_id = remediation.id
    async with tenant_scoped(sf, b) as (_session, repo):
        assert await repo.read_write_gate() is None
        assert (await repo.write_gate()).paused
        assert await repo.unresolved_remediations() == []
        assert not await repo.reconcile_remediation(
            remediation_id, actor="admin-b", reason="not my tenant"
        )
    async with tenant_scoped(sf, a) as (_session, repo):
        assert len(await repo.unresolved_remediations()) == 1
        assert (await repo.write_gate()).changed_by == "admin-a"


async def test_leadership_epoch_fencing_is_tenant_isolated(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    for tenant in (a, b):
        async with tenant_scoped(sf, tenant) as (session, _repo):
            session.add(LeadershipEpoch(tenant_id=tenant, epoch=1))
    async with tenant_scoped(sf, a) as (session, _repo):
        await fence_transaction(session, LeadershipToken(tenant_id=a, epoch=1))
        with pytest.raises(StaleLeadership):
            await fence_transaction(session, LeadershipToken(tenant_id=b, epoch=1))


async def test_llm_usage_is_tenant_isolated_and_fenced(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    run_id = uuid.uuid4()
    async with tenant_scoped(sf, a) as (session, repo):
        session.add(LeadershipEpoch(tenant_id=a, epoch=1))
        await repo.start_llm_usage(run_id=run_id, epoch=1, provider="test", model="m", prices=None)
    async with tenant_scoped(sf, b) as (session, repo):
        assert (await repo.monthly_llm_usage(datetime.now(UTC))).pending_calls == 0
        assert (await session.execute(text("SELECT count(*) FROM llm_usage"))).scalar_one() == 0
        with pytest.raises(LLMUsageConflict):
            await repo.mark_llm_usage_unknown(run_id, "missing_usage")
    async with tenant_scoped(sf, a) as (session, _repo):
        await session.execute(
            text("UPDATE leadership_epochs SET epoch = 2 WHERE tenant_id = :tenant"),
            {"tenant": a},
        )
    stale = create_fenced_session_factory(rls_engine, LeadershipToken(tenant_id=a, epoch=1))
    with pytest.raises(StaleLeadership):
        async with tenant_scoped(stale, a) as (_session, repo):
            await repo.mark_llm_usage_unknown(run_id, "missing_usage")
    current = create_fenced_session_factory(rls_engine, LeadershipToken(tenant_id=a, epoch=2))
    async with tenant_scoped(current, a) as (_session, repo):
        assert await repo.recover_llm_usage(current_epoch=2) == 1
        assert (await repo.monthly_llm_usage(datetime.now(UTC))).unknown_calls == 1


async def test_llm_rate_permits_are_tenant_isolated(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    factory = create_session_factory(rls_engine)
    run_id = uuid.uuid4()
    async with tenant_scoped(factory, a) as (_, repo):
        assert await repo.acquire_llm_permit(
            run_id=run_id, max_per_minute=1, max_concurrent=1, lease_seconds=60
        )
    async with tenant_scoped(factory, b) as (session, repo):
        assert (
            await session.execute(text("SELECT count(*) FROM llm_rate_permits"))
        ).scalar_one() == 0
        await repo.release_llm_permit(run_id)
        assert await repo.acquire_llm_permit(
            run_id=uuid.uuid4(), max_per_minute=1, max_concurrent=1, lease_seconds=60
        )
    async with tenant_scoped(factory, a) as (_, repo):
        assert not await repo.acquire_llm_permit(
            run_id=uuid.uuid4(), max_per_minute=1, max_concurrent=1, lease_seconds=60
        )


async def test_epoch_acquisition_and_session_fence_with_forced_rls(
    rls_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    await _seed_tenants(rls_engine, tenant)
    url = rls_engine.url.render_as_string(hide_password=False)
    async with PostgresLeadership(url, tenant) as leader:
        assert await leader.try_acquire()
        token = await leader.advance_epoch()
        factory = create_fenced_session_factory(rls_engine, token)
        async with tenant_scoped(factory, tenant) as (_session, repo):
            await repo.pause_writes(actor="leadership", reason="RLS test")
            assert (await repo.read_write_gate()).paused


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


async def test_queued_start_cannot_be_claimed_across_tenants(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    async with tenant_scoped(sf, a) as (_session, repo):
        incident = await repo.add_incident_unless_open(
            correlation_id=uuid.uuid4(),
            alert_source="manual",
            alert_payload={},
            reported_by="test",
            fingerprint=str(uuid.uuid4()),
        )
        assert incident is not None
        incident_id = incident.id
    async with rls_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(b)})
        result = await conn.execute(
            text("UPDATE incidents SET start_dispatch = 'claimed' WHERE id = :id RETURNING id"),
            {"id": incident_id},
        )
        assert result.scalar_one_or_none() is None
    async with tenant_scoped(sf, a) as (_session, repo):
        incident = await repo.get_incident(incident_id)
        assert incident is not None
        assert incident.start_dispatch == "queued"


async def test_approval_decision_cannot_be_submitted_or_confirmed_across_tenants(
    rls_engine: AsyncEngine,
) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    async with tenant_scoped(sf, a) as (_session, repo):
        incident = await repo.add_incident(
            correlation_id=uuid.uuid4(), status="open", alert_source="manual", alert_payload={}
        )
        approval = await repo.add_approval(
            incident_id=incident.id,
            proposed_action={"action_type": "restart"},
            reason="test",
            expected_impact="test",
            risk_score=0.1,
            rollback_plan="test",
            verification={"checks": []},
        )
        approval_id = approval.id
    async with tenant_scoped(sf, b) as (_session, repo):
        assert (
            await repo.submit_approval_decision(
                approval_id, decision="approved", decided_by="other", notes=None
            )
            is None
        )
    async with tenant_scoped(sf, a) as (_session, repo):
        assert await repo.submit_approval_decision(
            approval_id, decision="approved", decided_by="owner", notes=None
        )
        await repo.require_approval_resume_review()
    async with tenant_scoped(sf, b) as (_session, repo):
        assert (
            await repo.confirm_approval_resume(
                approval_id, confirmed_by="other", justification="test"
            )
            is None
        )
        assert not await repo.claim_approval_resume(approval_id)
    async with tenant_scoped(sf, a) as (_session, repo):
        approval = await repo.get_approval(approval_id)
        assert approval is not None
        assert approval.resume_dispatch == "review"
        assert approval.decision_request is not None
        assert approval.decision_request["decided_by"] == "owner"


async def test_remediation_intent_is_tenant_scoped(rls_engine: AsyncEngine) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed_tenants(rls_engine, a, b)
    sf = create_session_factory(rls_engine)
    async with tenant_scoped(sf, a) as (_session, repo):
        await repo.unpause_writes(actor="admin", reason="test setup")
        incident = await repo.add_incident(
            correlation_id=uuid.uuid4(), status="open", alert_source="manual", alert_payload={}
        )
        approval = await repo.add_approval(
            incident_id=incident.id,
            proposed_action={"action_type": "restart"},
            reason="test",
            expected_impact="test",
            risk_score=0.1,
            rollback_plan="test",
            verification={"checks": []},
        )
        intent = await repo.create_remediation_intent(
            incident_id=incident.id,
            approval_id=approval.id,
            action_type="restart",
            action_input={},
        )
        assert intent is not None
        approval_id, intent_id = approval.id, intent.id
    async with tenant_scoped(sf, b) as (_session, repo):
        assert await repo.get_remediation_intent(approval_id) is None
        assert await repo.mark_interrupted_remediations_unknown() == []
        with pytest.raises(RuntimeError, match="no longer executing"):
            await repo.finish_remediation_intent(intent_id, status="succeeded", output={})
    async with tenant_scoped(sf, a) as (_session, repo):
        intent = await repo.get_remediation_intent(approval_id)
        assert intent is not None and intent.status == "executing"
