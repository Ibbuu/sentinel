"""Unit tests for sentinel.config — no network, no DB."""

import pytest

from sentinel.config import Settings
from sentinel.tenancy import DEFAULT_TENANT_ID


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTINEL_DATABASE_URL", "postgresql+psycopg://u:p@h:5432/sentinel")
    monkeypatch.setenv("SENTINEL_S3_BUCKET", "sentinel-bucket")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")


def test_settings_load_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    settings = Settings()
    assert settings.database_url.endswith("/sentinel")
    assert settings.s3_bucket == "sentinel-bucket"
    assert settings.anthropic_api_key == "sk-ant-test"


def test_defaults_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    settings = Settings()
    assert settings.tenant_id == DEFAULT_TENANT_ID
    assert settings.aws_region == "us-east-1"
    assert settings.log_level == "INFO"
    assert settings.slack_webhook_url is None
    # The read-only MCP default must never point at the write server.
    assert "readonly" in settings.k8s_mcp_readonly_url
    assert settings.k8s_mcp_readonly_url != settings.k8s_mcp_write_url


def test_anthropic_key_read_unprefixed(monkeypatch: pytest.MonkeyPatch) -> None:
    """ANTHROPIC_API_KEY is read without the SENTINEL_ prefix, matching the
    convention the rest of the repo already uses."""
    monkeypatch.setenv("SENTINEL_DATABASE_URL", "postgresql+psycopg://u:p@h/sentinel")
    monkeypatch.setenv("SENTINEL_S3_BUCKET", "bucket")
    monkeypatch.delenv("SENTINEL_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-unprefixed")
    assert Settings().anthropic_api_key == "sk-ant-unprefixed"


def test_missing_required_field_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "SENTINEL_DATABASE_URL",
        "SENTINEL_S3_BUCKET",
        "ANTHROPIC_API_KEY",
        "SENTINEL_ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValueError):
        Settings()


@pytest.mark.parametrize(
    "values",
    [
        {"tracing_endpoint": "http://traces.internal"},
        {"tracing_endpoint": "https://user:password@traces.internal"},
        {"tracing_endpoint": "https://traces.internal?api_key=secret"},
        {
            "tracing_endpoint": "https://traces.internal",
            "tracing_api_key": "test-key",
            "tracing_project": "sentinel",
        },
        {
            "tracing_endpoint": "https://traces.internal",
            "tracing_api_key": "test-key",
            "tracing_project": "sentinel",
            "tracing_sampling_rate": 1.1,
        },
    ],
)
def test_trace_configuration_fails_closed(values: dict) -> None:
    with pytest.raises(ValueError):
        Settings(database_url="postgresql+psycopg://localhost/db", s3_bucket="test", **values)


def test_trace_configuration_accepts_explicit_customer_endpoint() -> None:
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        tracing_endpoint="https://traces.internal",
        tracing_api_key="test-key",
        tracing_project="sentinel",
        tracing_sampling_rate=0.25,
    )
    assert settings.tracing_sampling_rate == 0.25
    assert "test-key" not in repr(settings)


def test_llm_budget_requires_explicit_limits_and_prices() -> None:
    with pytest.raises(ValueError, match="LLM budget"):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            s3_bucket="test",
            llm_budget_enabled=True,
        )
    settings = Settings(
        database_url="postgresql+psycopg://localhost/db",
        s3_bucket="test",
        llm_budget_enabled=True,
        llm_monthly_token_limit=100000,
        llm_monthly_usd_limit="50",
        llm_warning_fraction="0.8",
        llm_input_price="2.5",
        llm_output_price="10",
    )
    assert settings.llm_budget_enabled
    assert settings.llm_monthly_token_limit == 100000


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_monthly_token_limit": 0},
        {"llm_monthly_usd_limit": "NaN"},
        {"llm_warning_fraction": "1.1"},
        {"llm_input_price": "-1"},
        {"llm_output_price": "1000000001"},
    ],
)
def test_invalid_llm_budget_values_are_rejected(overrides: dict) -> None:
    values = {
        "database_url": "postgresql+psycopg://localhost/db",
        "s3_bucket": "test",
        "llm_budget_enabled": True,
        "llm_monthly_token_limit": 100000,
        "llm_monthly_usd_limit": "50",
        "llm_warning_fraction": "0.8",
        "llm_input_price": "2.5",
        "llm_output_price": "10",
    }
    values.update(overrides)
    with pytest.raises(ValueError):
        Settings(**values)
