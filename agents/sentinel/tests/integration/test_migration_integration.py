"""Integration tests for the 0001_phase1_core migration against real Postgres."""

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from sentinel.db.models import ALL_TABLES

pytestmark = pytest.mark.integration


def test_upgrade_creates_tables_indexes_and_seed(
    postgres_url: str, migration_config: Config
) -> None:
    command.upgrade(migration_config, "head")

    engine = sa.create_engine(postgres_url)
    try:
        inspector = sa.inspect(engine)
        tables = set(inspector.get_table_names())
        for table in ALL_TABLES:
            assert table in tables, f"{table} was not created"
        assert "alembic_version" in tables

        with engine.connect() as conn:
            # Seed tenant present exactly once (design §6.3).
            names = conn.execute(sa.text("SELECT name FROM tenants")).scalars().all()
            assert names == ["default"]

            # The partial index from ADR 0004 exists (not just any index).
            approval_indexes = (
                conn.execute(
                    sa.text("SELECT indexname FROM pg_indexes WHERE tablename = 'approvals'")
                )
                .scalars()
                .all()
            )
            assert "ix_approvals_pending" in approval_indexes

            # The named CHECK constraints from ADR 0004 were created.
            checks = (
                conn.execute(sa.text("SELECT conname FROM pg_constraint WHERE contype = 'c'"))
                .scalars()
                .all()
            )
            assert "valid_severity" in checks

            # ADR 0007 (migration 0004): the partial dedup index + new columns.
            incident_indexes = (
                conn.execute(
                    sa.text("SELECT indexname FROM pg_indexes WHERE tablename = 'incidents'")
                )
                .scalars()
                .all()
            )
            assert "ix_incidents_dedup_active" in incident_indexes

            def _columns(table: str) -> set[str]:
                return set(
                    conn.execute(
                        sa.text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = :t"
                        ),
                        {"t": table},
                    ).scalars()
                )

            assert "fingerprint" in _columns("incidents")
            assert "start_dispatch" in _columns("incidents")
            assert "resumeable" in _columns("approvals")
            assert {
                "decision_request",
                "decision_submitted_at",
                "resume_dispatch",
                "resume_confirmed_by",
                "resume_confirmation",
                "resume_confirmed_at",
            } <= _columns("approvals")
            assert "ix_incidents_queued_starts" in incident_indexes
            assert "valid_start_dispatch" in checks
            assert "valid_approval_resume_dispatch" in checks
            assert "ix_approvals_queued_resumes" in approval_indexes
            assert "intent_guard" in _columns("remediations")
            assert {"reconciled_by", "reconciliation", "reconciled_at"} <= _columns("remediations")
            gate = conn.execute(sa.text("SELECT paused, changed_by FROM write_gates")).one()
            assert gate.paused is False and gate.changed_by == "migration"
            remediation_indexes = (
                conn.execute(
                    sa.text("SELECT indexname FROM pg_indexes WHERE tablename = 'remediations'")
                )
                .scalars()
                .all()
            )
            assert "ix_remediation_approval_intent" in remediation_indexes
    finally:
        engine.dispose()


def test_downgrade_drops_everything(postgres_url: str, migration_config: Config) -> None:
    command.upgrade(migration_config, "head")
    command.downgrade(migration_config, "base")

    engine = sa.create_engine(postgres_url)
    try:
        remaining = set(sa.inspect(engine).get_table_names())
        for table in ALL_TABLES:
            assert table not in remaining, f"{table} survived downgrade"
    finally:
        engine.dispose()
