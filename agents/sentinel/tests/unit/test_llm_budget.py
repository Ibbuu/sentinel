"""Thresholds apply to observed UTC-month usage without blocking requests."""

from datetime import UTC, datetime
from decimal import Decimal

from sentinel.config import Settings
from sentinel.llm_budget import budget_status
from sentinel.llm_usage import MonthlyUsage


def test_budget_thresholds_and_uncertainty_are_explicit() -> None:
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        llm_budget_enabled=True,
        llm_monthly_token_limit=100,
        llm_monthly_usd_limit=Decimal("10"),
        llm_warning_fraction=Decimal("0.8"),
        llm_input_price=Decimal("1"),
        llm_output_price=Decimal("2"),
    )
    month = datetime(2026, 12, 1, tzinfo=UTC)
    snapshot = MonthlyUsage(
        period_start=month,
        period_end=datetime(2027, 1, 1, tzinfo=UTC),
        input_tokens=60,
        output_tokens=20,
        estimated_cost_usd=Decimal("8"),
        completed_calls=4,
        unpriced_calls=1,
        unknown_calls=2,
        pending_calls=1,
    )
    result = budget_status(snapshot, settings)
    assert result["token_warning"] is True
    assert result["spend_warning"] is True
    assert result["estimated_cost_usd"] == "8"
    assert result["unpriced_calls"] == 1
    assert result["unknown_calls"] == 2
    assert result["pending_calls"] == 1
    assert result["accounting_may_be_incomplete"] is True
