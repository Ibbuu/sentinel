"""Unit tests for the LLM provider factory (ADR 0010).

The API-key fields use ``validation_alias`` (they read ``OPENAI_API_KEY`` /
``ANTHROPIC_API_KEY``), so these tests drive them through the environment and
disable ``.env`` (``_env_file=None``) to stay isolated from the ambient env.
"""

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI

from sentinel.config import Settings
from sentinel.llm import LLMConfigError, build_chat_model


def _settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    provider: str = "anthropic",
    anthropic: str | None = None,
    openai: str | None = None,
) -> Settings:
    for var in (
        "ANTHROPIC_API_KEY",
        "SENTINEL_ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "SENTINEL_OPENAI_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    if anthropic is not None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", anthropic)
    if openai is not None:
        monkeypatch.setenv("OPENAI_API_KEY", openai)
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql+psycopg://u:p@localhost/s",
        s3_bucket="b",
        llm_provider=provider,  # type: ignore[arg-type]
    )


def test_anthropic_is_the_default_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build_chat_model(_settings(monkeypatch, anthropic="sk-ant-x"))
    assert isinstance(model, ChatAnthropic)


def test_openai_selected_by_config(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build_chat_model(_settings(monkeypatch, provider="openai", openai="sk-openai-x"))
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "gpt-4o"


def test_missing_key_for_selected_provider_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LLMConfigError, match="OPENAI_API_KEY"):
        build_chat_model(_settings(monkeypatch, provider="openai"))
    with pytest.raises(LLMConfigError, match="ANTHROPIC_API_KEY"):
        build_chat_model(_settings(monkeypatch, provider="anthropic"))


def test_other_providers_key_not_required(monkeypatch: pytest.MonkeyPatch) -> None:
    # openai selected + only the openai key set → fine, no anthropic key needed.
    model = build_chat_model(_settings(monkeypatch, provider="openai", openai="sk-openai-x"))
    assert isinstance(model, ChatOpenAI)
