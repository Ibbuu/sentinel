"""Ingestion dedup fingerprint + approvals.resumeable flag.

Revision ID: 0004_dedup_and_resumeable
Revises: 0003_verification_jsonb
Create Date: 2026-08 (Phase 1, chunk 5)

Per ADR 0007. The revision id is kept short: Alembic's ``alembic_version``
is ``VARCHAR(32)`` and a longer id fails at the version bump on a real
database (offline ``--sql`` render does not catch it).
"""

from pathlib import Path

from alembic import op

# revision identifiers, used by Alembic.
revision = "0004_dedup_and_resumeable"
down_revision = "0003_verification_jsonb"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).with_suffix(".sql")


def _statements(sql: str) -> list[str]:
    # Strips ``--`` line comments and splits on ``;``. Sufficient for our
    # migrations (plain DDL). It would MISBREAK on ``--`` inside a string
    # literal, ``$$ ... $$`` bodies, or semicolons inside a function body — if
    # a future migration needs those, inline its SQL in the .py (skip this
    # helper) or move to sqlparse. Not needed preemptively.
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
    op.execute("DROP INDEX IF EXISTS ix_incidents_dedup_active")
    op.execute("ALTER TABLE incidents DROP COLUMN fingerprint")
    op.execute("ALTER TABLE approvals DROP COLUMN resumeable")
