"""Convert approvals.verification to JSONB.

Revision ID: 0003_approvals_verification_jsonb
Revises: 0002_event_deliveries
Create Date: 2026-08 (Phase 1, chunk 4)

Per ADR 0004 §Amendment (verification as structured checks). Downgrade
converts back to TEXT (rendering the JSON as text).
"""

from pathlib import Path

from alembic import op

# revision identifiers, used by Alembic.
revision = "0003_approvals_verification_jsonb"
down_revision = "0002_event_deliveries"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).with_suffix(".sql")


def _statements(sql: str) -> list[str]:
    stripped_lines = []
    for line in sql.splitlines():
        comment_at = line.find("--")
        if comment_at != -1:
            line = line[:comment_at]
        stripped_lines.append(line)
    joined = "\n".join(stripped_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def upgrade() -> None:
    for statement in _statements(_SQL_FILE.read_text(encoding="utf-8")):
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE approvals ALTER COLUMN verification TYPE TEXT USING verification::text")
