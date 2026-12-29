from datetime import UTC, datetime, timedelta

import pytest

from sentinel.db.repository import AuditLedgerConflict, _check_audit_backlog_age


def test_backlog_age_boundary_and_future_timestamp() -> None:
    recorded = datetime(2026, 1, 1, tzinfo=UTC)
    limit = timedelta(seconds=60)
    _check_audit_backlog_age(recorded, recorded + limit - timedelta(microseconds=1), limit)
    with pytest.raises(AuditLedgerConflict, match="overdue"):
        _check_audit_backlog_age(recorded, recorded + limit, limit)
    with pytest.raises(AuditLedgerConflict, match="future"):
        _check_audit_backlog_age(recorded, recorded - timedelta(microseconds=1), limit)
