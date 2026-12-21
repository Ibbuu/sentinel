"""Guard each new approved remediation against duplicate execution.

Revision ID: 0009_remediation_intent
Revises: 0008_approval_dispatch
"""

from alembic import op

revision = "0009_remediation_intent"
down_revision = "0008_approval_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE remediations ADD COLUMN intent_guard BOOLEAN")
    op.execute(
        "CREATE UNIQUE INDEX ix_remediation_approval_intent "
        "ON remediations (tenant_id, approval_id) WHERE intent_guard IS TRUE"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_remediation_approval_intent")
    op.execute("ALTER TABLE remediations DROP COLUMN intent_guard")
