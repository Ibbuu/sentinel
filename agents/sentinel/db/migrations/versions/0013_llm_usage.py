"""Tenant-isolated model-call accounting.

Revision ID: 0013_llm_usage
Revises: 0012_deployment_identity
"""

from alembic import op

revision = "0013_llm_usage"
down_revision = "0012_deployment_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE llm_usage (
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            run_id UUID NOT NULL,
            epoch BIGINT NOT NULL CHECK (epoch > 0),
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL CHECK (status IN ('pending', 'completed', 'unknown')),
            unknown_reason TEXT,
            input_price NUMERIC,
            output_price NUMERIC,
            cache_read_price NUMERIC,
            cache_creation_price NUMERIC,
            input_tokens BIGINT,
            output_tokens BIGINT,
            total_tokens BIGINT,
            cache_read_tokens BIGINT,
            cache_creation_tokens BIGINT,
            unsupported_details BOOLEAN,
            estimated_cost_usd NUMERIC,
            PRIMARY KEY (tenant_id, run_id),
            CHECK (
                (status = 'pending' AND finished_at IS NULL AND unknown_reason IS NULL)
                OR (status = 'unknown' AND finished_at IS NOT NULL AND unknown_reason IS NOT NULL)
                OR (status = 'completed' AND finished_at IS NOT NULL AND unknown_reason IS NULL
                    AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                    AND total_tokens IS NOT NULL AND cache_read_tokens IS NOT NULL
                    AND cache_creation_tokens IS NOT NULL AND unsupported_details IS NOT NULL)
            )
        )
        """
    )
    op.execute("CREATE INDEX ix_llm_usage_month ON llm_usage (tenant_id, started_at)")
    op.execute("ALTER TABLE llm_usage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE llm_usage FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON llm_usage "
        "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE llm_usage")
