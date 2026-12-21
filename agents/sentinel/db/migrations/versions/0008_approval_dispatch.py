"""Persist submitted approval decisions and their dispatch state.

Revision ID: 0008_approval_dispatch
Revises: 0007_durable_starts
"""

from pathlib import Path

from alembic import op

revision = "0008_approval_dispatch"
down_revision = "0007_durable_starts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in ddl.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX ix_approvals_queued_resumes")
    op.execute("ALTER TABLE approvals DROP CONSTRAINT valid_approval_resume_dispatch")
    op.execute("ALTER TABLE approvals DROP COLUMN resume_confirmed_at")
    op.execute("ALTER TABLE approvals DROP COLUMN resume_confirmation")
    op.execute("ALTER TABLE approvals DROP COLUMN resume_confirmed_by")
    op.execute("ALTER TABLE approvals DROP COLUMN resume_dispatch")
    op.execute("ALTER TABLE approvals DROP COLUMN decision_submitted_at")
    op.execute("ALTER TABLE approvals DROP COLUMN decision_request")
