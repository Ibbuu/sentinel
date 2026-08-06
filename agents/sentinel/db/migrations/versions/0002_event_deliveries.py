"""Outbox per-subscriber delivery tracking.

Revision ID: 0002_event_deliveries
Revises: 0001_phase1_core
Create Date: 2026-08 (Phase 1, chunk 2)

Forward DDL is the ADR 0004 amendment's ``event_deliveries`` schema, kept
verbatim in the sibling ``0002_event_deliveries.sql`` and executed
statement-by-statement (same transport approach as 0001).
"""

from pathlib import Path

from alembic import op

# revision identifiers, used by Alembic.
revision = "0002_event_deliveries"
down_revision = "0001_phase1_core"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).with_suffix(".sql")


def _statements(sql: str) -> list[str]:
    """Split a SQL script into statements: strip ``--`` comments, split on
    ``;``. Safe here — no statement has a ``;`` or ``--`` inside a literal."""

    stripped_lines = []
    for line in sql.splitlines():
        comment_at = line.find("--")
        if comment_at != -1:
            line = line[:comment_at]
        stripped_lines.append(line)
    joined = "\n".join(stripped_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def upgrade() -> None:
    ddl = _SQL_FILE.read_text(encoding="utf-8")
    for statement in _statements(ddl):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS event_deliveries CASCADE")
    op.execute("DROP TYPE IF EXISTS event_delivery_status")
