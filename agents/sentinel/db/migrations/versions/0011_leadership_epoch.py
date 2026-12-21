"""Epoch rows for experimental transaction fencing.

Revision ID: 0011_leadership_epoch
Revises: 0010_write_gate
"""

from alembic import op

revision = "0011_leadership_epoch"
down_revision = "0010_write_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE leadership_epochs ("
        "tenant_id UUID PRIMARY KEY REFERENCES tenants(id), "
        "epoch BIGINT NOT NULL CHECK (epoch > 0))"
    )
    op.execute("ALTER TABLE leadership_epochs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE leadership_epochs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON leadership_epochs "
        "USING (tenant_id = current_setting('app.tenant_id')::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE leadership_epochs")
