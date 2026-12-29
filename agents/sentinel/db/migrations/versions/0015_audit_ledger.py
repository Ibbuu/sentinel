"""Experimental tenant-scoped audit ledger storage.

Revision ID: 0015_audit_ledger
Revises: 0014_llm_rate_limit
"""

from alembic import op

revision = "0015_audit_ledger"
down_revision = "0014_llm_rate_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE audit_streams (
            tenant_id UUID PRIMARY KEY REFERENCES tenants(id),
            stream_id UUID NOT NULL,
            head_sequence BIGINT NOT NULL CHECK (head_sequence >= 0),
            head_digest TEXT NOT NULL CHECK (head_digest ~ '^[0-9a-f]{64}$'),
            UNIQUE (tenant_id, stream_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE audit_records (
            tenant_id UUID NOT NULL,
            stream_id UUID NOT NULL,
            sequence BIGINT NOT NULL CHECK (sequence > 0),
            event_id UUID NOT NULL,
            canonical_bytes BYTEA NOT NULL,
            digest TEXT NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
            PRIMARY KEY (tenant_id, stream_id, sequence),
            UNIQUE (tenant_id, event_id),
            FOREIGN KEY (tenant_id, stream_id) REFERENCES audit_streams(tenant_id, stream_id)
        )
        """
    )
    for table in ("audit_streams", "audit_records"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
        )


def downgrade() -> None:
    op.execute("DROP TABLE audit_records")
    op.execute("DROP TABLE audit_streams")
