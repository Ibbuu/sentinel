"""Persist audit checkpoint progress and database-recorded arrival time.

Revision ID: 0016_audit_checkpoint
Revises: 0015_audit_ledger
"""

from alembic import op

revision = "0016_audit_checkpoint"
down_revision = "0015_audit_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE audit_streams "
        "ADD COLUMN acknowledged_sequence BIGINT NOT NULL DEFAULT 0, "
        "ADD COLUMN acknowledged_digest TEXT NOT NULL DEFAULT repeat('0', 64), "
        "ADD CONSTRAINT audit_ack_sequence CHECK "
        "(acknowledged_sequence >= 0 AND acknowledged_sequence <= head_sequence), "
        "ADD CONSTRAINT audit_ack_digest CHECK (acknowledged_digest ~ '^[0-9a-f]{64}$')"
    )
    op.execute(
        "ALTER TABLE audit_records ADD COLUMN recorded_at TIMESTAMPTZ "
        "NOT NULL DEFAULT TIMESTAMPTZ '1970-01-01 00:00:00+00'"
    )
    op.execute("ALTER TABLE audit_records ALTER COLUMN recorded_at SET DEFAULT clock_timestamp()")


def downgrade() -> None:
    op.execute("ALTER TABLE audit_records DROP COLUMN recorded_at")
    op.execute(
        "ALTER TABLE audit_streams DROP CONSTRAINT audit_ack_digest, "
        "DROP CONSTRAINT audit_ack_sequence, DROP COLUMN acknowledged_digest, "
        "DROP COLUMN acknowledged_sequence"
    )
