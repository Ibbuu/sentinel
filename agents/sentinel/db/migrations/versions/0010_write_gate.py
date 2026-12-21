"""Durable tenant write gate.

Revision ID: 0010_write_gate
Revises: 0009_remediation_intent
"""

from alembic import op

revision = "0010_write_gate"
down_revision = "0009_remediation_intent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE write_gates ("
        "tenant_id UUID PRIMARY KEY REFERENCES tenants(id), "
        "paused BOOLEAN NOT NULL DEFAULT TRUE, "
        "reason TEXT NOT NULL, changed_by TEXT NOT NULL, "
        "changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
    )
    op.execute(
        "INSERT INTO write_gates (tenant_id, paused, reason, changed_by) "
        "SELECT id, FALSE, 'existing deployment', 'migration' FROM tenants"
    )
    op.execute("ALTER TABLE write_gates ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE write_gates FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON write_gates "
        "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
    )
    op.execute("ALTER TABLE remediations ADD COLUMN reconciled_by TEXT")
    op.execute("ALTER TABLE remediations ADD COLUMN reconciliation TEXT")
    op.execute("ALTER TABLE remediations ADD COLUMN reconciled_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE remediations DROP COLUMN reconciled_at")
    op.execute("ALTER TABLE remediations DROP COLUMN reconciliation")
    op.execute("ALTER TABLE remediations DROP COLUMN reconciled_by")
    op.execute("DROP TABLE write_gates")
