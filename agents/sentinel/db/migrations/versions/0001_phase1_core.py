"""Phase 1 core schema.

Revision ID: 0001_phase1_core
Revises:
Create Date: 2026-08 (Phase 1, chunk 1)

The forward DDL is ADR 0004 verbatim, kept in the sibling
``0001_phase1_core.sql`` file and executed here statement-by-statement.
Keeping the DDL as SQL (rather than paraphrasing it into Alembic ops) is the
locked decision for this migration: ADR 0004 is authoritative, the
migration is transport, and paraphrasing would drift on CHECK constraints,
partial indexes, and array types.
"""

from pathlib import Path

from alembic import op

# revision identifiers, used by Alembic.
revision = "0001_phase1_core"
down_revision = None
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).with_suffix(".sql")

# Reverse dependency order for teardown: children before the tables they
# reference, tenants last.
_DROP_ORDER = (
    "events",
    "verifications",
    "remediations",
    "approvals",
    "hypotheses",
    "evidence",
    "plans",
    "manual_report_attachments",
    "manual_reports",
    "incidents",
    "tenants",
)


def _statements(sql: str) -> list[str]:
    """Split a SQL script into individual statements.

    Strips ``--`` line comments, then splits on ``;``. Safe for this file:
    no statement contains a semicolon or ``--`` inside a string literal.
    Executing statement-by-statement gives a precise error location if any
    DDL fails on the target Postgres.
    """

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
    for table in _DROP_ORDER:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
