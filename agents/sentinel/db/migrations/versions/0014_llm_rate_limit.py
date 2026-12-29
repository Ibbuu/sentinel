"""Shared per-tenant LLM admission permits.

Revision ID: 0014_llm_rate_limit
Revises: 0013_llm_usage
"""

from alembic import op

revision = "0014_llm_rate_limit"
down_revision = "0013_llm_usage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE llm_rate_locks (tenant_id UUID PRIMARY KEY REFERENCES tenants(id))")
    op.execute(
        "CREATE TABLE llm_rate_permits ("
        "tenant_id UUID NOT NULL REFERENCES tenants(id), "
        "run_id UUID NOT NULL, started_at TIMESTAMPTZ NOT NULL, "
        "expires_at TIMESTAMPTZ NOT NULL, released_at TIMESTAMPTZ, "
        "PRIMARY KEY (tenant_id, run_id))"
    )
    op.execute(
        "CREATE INDEX ix_llm_rate_permits_started ON llm_rate_permits (tenant_id, started_at)"
    )
    for table in ("llm_rate_locks", "llm_rate_permits"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
        )


def downgrade() -> None:
    op.execute("DROP TABLE llm_rate_permits")
    op.execute("DROP TABLE llm_rate_locks")
