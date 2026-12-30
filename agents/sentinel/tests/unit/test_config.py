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


def test_runtime_evidence_url_is_http_only_bounded() -> None:
    base = {"database_url": "postgresql+psycopg://localhost/db", "s3_bucket": "test"}
    assert Settings(**base).runtime_evidence_url is None
    settings = Settings(
        **base,
        runtime_evidence_url="https://evidence.example",
    )
    assert settings.runtime_evidence_url == "https://evidence.example"
    with pytest.raises(ValueError, match="runtime evidence"):
        Settings(
            **base,
            runtime_evidence_url="ftp://evidence.example",
        )
    with pytest.raises(ValueError, match="runtime evidence"):
        Settings(
            **base,
            runtime_evidence_url="https://user:pass@evidence.example",
        )


def test_audit_configuration_requires_explicit_preenrollment() -> None:
    base = {"database_url": "postgresql+psycopg://localhost/db", "s3_bucket": "test"}
    with pytest.raises(ValueError, match="audit requires"):
        Settings(**base, audit_enabled=True)
    with pytest.raises(ValueError, match="requires audit_enabled"):
        Settings(
            **base,
            audit_collector_url="https://collector.example/checkpoints",
            audit_collector_token="a" * 32,
            audit_stream_id=DEFAULT_TENANT_ID,
        )
    settings = Settings(
        **base,
        audit_enabled=True,
        audit_collector_url="https://collector.example/checkpoints",
        audit_collector_token="a" * 32,
        audit_stream_id=DEFAULT_TENANT_ID,
    )
    assert settings.audit_enabled
    assert settings.audit_stream_id == DEFAULT_TENANT_ID
    assert "a" * 32 not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "http://collector.example",
        "https://collector.example?token=x",
        "https://collector.example:99999",
        "https://user:pass@collector.example",
    ],
)
def test_audit_collector_url_is_https_only(url: str) -> None:
    with pytest.raises(ValueError, match="audit collector"):
        Settings(
            database_url="postgresql+psycopg://localhost/db",
            s3_bucket="test",
            audit_enabled=True,
            audit_collector_url=url,
            audit_collector_token="a" * 32,
            audit_stream_id=DEFAULT_TENANT_ID,
        )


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


def test_llm_rate_limit_requires_all_explicit_values() -> None:
    base = {"database_url": "postgresql+psycopg://localhost/db", "s3_bucket": "test"}
    with pytest.raises(ValueError, match="LLM rate limit"):
        Settings(**base, llm_rate_limit_enabled=True)
    with pytest.raises(ValueError, match="LLM rate limit"):
        Settings(**base, llm_requests_per_minute=1)
    settings = Settings(
        **base,
        llm_rate_limit_enabled=True,
        llm_requests_per_minute=10,
        llm_max_concurrent=2,
        llm_rate_wait_seconds=5,
    )
    assert settings.llm_max_concurrent == 2


def test_per_node_models_require_matching_prices_when_budgeting() -> None:
    params = {
        "database_url": "postgresql+psycopg://localhost/db",
        "s3_bucket": "test",
        "llm_budget_enabled": True,
        "llm_monthly_token_limit": 100,
        "llm_monthly_usd_limit": "10",
        "llm_warning_fraction": "0.8",
        "llm_input_price": "1",
        "llm_output_price": "2",
        "llm_node_models": {"planner": "alternative"},
    }
    with pytest.raises(ValueError, match="prices"):
        Settings(**params)
    settings = Settings(
        **params,
        llm_model_prices={"alternative": {"input_per_million": "3", "output_per_million": "4"}},
    )
    assert settings.llm_node_models["planner"] == "alternative"
    assert settings.llm_model_prices["alternative"].input_per_million == 3


def test_per_node_model_names_and_nodes_are_validated() -> None:
    params = {"database_url": "postgresql+psycopg://localhost/db", "s3_bucket": "test"}
    with pytest.raises(ValueError):
        Settings(**params, llm_node_models={"unknown": "model"})
    with pytest.raises(ValueError):
        Settings(**params, llm_node_models={"planner": "  "})
    with pytest.raises(ValueError):
        Settings(
            **params,
            llm_model_prices={"other": {"input_per_million": "-1", "output_per_million": "4"}},
        )
    with pytest.raises(ValueError):
        Settings(
            **params,
            llm_model_prices={
                "other": {"input_per_million": "0.0000000000001", "output_per_million": "4"}
            },
        )


def test_per_node_model_settings_are_loaded_from_json_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SENTINEL_LLM_NODE_MODELS", '{"planner":"other"}')
    monkeypatch.setenv(
        "SENTINEL_LLM_MODEL_PRICES",
        '{"other":{"input_per_million":"3","output_per_million":"4"}}',
    )
    settings = Settings(database_url="postgresql+psycopg://localhost/db", s3_bucket="test")
    assert settings.llm_node_models == {"planner": "other"}
    assert settings.llm_model_prices["other"].output_per_million == 4


@pytest.mark.parametrize(
    "values",
    [
        {"llm_requests_per_minute": 0},
        {"llm_max_concurrent": 0},
        {"llm_rate_wait_seconds": float("inf")},
        {"llm_rate_wait_seconds": 901},
    ],
)
def test_invalid_llm_rate_limit_values_are_rejected(values: dict) -> None:
    params = {
        "database_url": "postgresql+psycopg://localhost/db",
        "s3_bucket": "test",
        "llm_rate_limit_enabled": True,
        "llm_requests_per_minute": 10,
        "llm_max_concurrent": 2,
        "llm_rate_wait_seconds": 5,
    }
    params.update(values)
    with pytest.raises(ValueError):
        Settings(**params)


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
