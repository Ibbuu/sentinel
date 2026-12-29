"""Protected audit retention and archive metadata.

Revision ID: 0017_audit_retention
Revises: 0016_audit_checkpoint
"""

from alembic import op

revision = "0017_audit_retention"
down_revision = "0016_audit_checkpoint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE audit_retention (
            tenant_id UUID PRIMARY KEY REFERENCES tenants(id),
            retention_days INTEGER NOT NULL CHECK (retention_days >= 30),
            archive_uri TEXT,
            changed_by TEXT NOT NULL,
            changed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE audit_archives (
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            stream_id UUID NOT NULL,
            from_sequence BIGINT NOT NULL CHECK (from_sequence > 0),
            to_sequence BIGINT NOT NULL CHECK (to_sequence >= from_sequence),
            archive_uri TEXT NOT NULL,
            sha256 TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            external_checkpoint_digest TEXT NOT NULL CHECK
                (external_checkpoint_digest ~ '^[0-9a-f]{64}$'),
            created_by TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, stream_id, from_sequence, to_sequence)
        )
        """
    )
    for table in ("audit_retention", "audit_archives"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
        )


def downgrade() -> None:
    op.execute("DROP TABLE audit_archives")
    op.execute("DROP TABLE audit_retention")
