"""Row-level security: defense-in-depth tenant isolation (ADR 0017 §5).

Revision ID: 0006_rls
Revises: 0004_dedup_and_resumeable
Create Date: 2026-08 (P0a — tenancy enforcement)

Forward DDL (ENABLE + FORCE ROW LEVEL SECURITY + a ``tenant_isolation`` policy
on every tenant-scoped table) is kept verbatim in the sibling ``0006_rls.sql``
and executed statement-by-statement (same transport as 0001-0004). 0005 is
retired (reverted interim episodic memory); the number stays skipped for
auditability.
"""

from pathlib import Path

from alembic import op

# revision identifiers, used by Alembic.
revision = "0006_rls"
down_revision = "0004_dedup_and_resumeable"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).with_suffix(".sql")

#: The tenant-scoped tables RLS is enabled on (kept in sync with 0006_rls.sql
#: and the TenantScoped ORM models). Used only by downgrade().
_TABLES = (
    "incidents",
    "plans",
    "evidence",
    "hypotheses",
    "approvals",
    "remediations",
    "verifications",
    "events",
    "event_deliveries",
    "manual_reports",
    "manual_report_attachments",
)


def _statements(sql: str) -> list[str]:
    """Split a SQL script into statements: strip ``--`` comments, split on ``;``."""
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
    for table in _TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
