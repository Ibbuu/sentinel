"""Persist incident-start dispatch state.

Revision ID: 0007_durable_starts
Revises: 0006_rls
"""

from pathlib import Path

from alembic import op

revision = "0007_durable_starts"
down_revision = "0006_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in ddl.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX ix_incidents_queued_starts")
    op.execute("ALTER TABLE incidents DROP CONSTRAINT valid_start_dispatch")
    op.execute("ALTER TABLE incidents DROP COLUMN start_dispatch")
