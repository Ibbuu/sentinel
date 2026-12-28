"""Bind a dedicated deployment to its tenant identity.

Revision ID: 0012_deployment_identity
Revises: 0011_leadership_epoch
"""

from alembic import op

revision = "0012_deployment_identity"
down_revision = "0011_leadership_epoch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE deployment_identity ("
        "singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton), "
        "tenant_id UUID NOT NULL REFERENCES tenants(id), "
        "tenant_name TEXT NOT NULL CHECK (length(trim(tenant_name)) > 0))"
    )
    op.execute(
        "INSERT INTO deployment_identity (tenant_id, tenant_name) "
        "SELECT id, name FROM tenants "
        "WHERE id = '00000000-0000-0000-0000-000000000001'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE deployment_identity")
