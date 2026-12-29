"""Unit tests for the LLM provider factory (ADR 0010).

The API-key fields use ``validation_alias`` (they read ``OPENAI_API_KEY`` /
``ANTHROPIC_API_KEY``), so these tests drive them through the environment and
disable ``.env`` (``_env_file=None``) to stay isolated from the ambient env.
"""

import json

import httpx
import pytest
from anthropic import AsyncAnthropic
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from openai import AsyncOpenAI

from sentinel.config import Settings
from sentinel.llm import LLMConfigError, build_chat_model


class InvocationCapture(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.params = None

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.params = kwargs["invocation_params"]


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


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("with_tools", [False, True])
async def test_anthropic_caching_request_reaches_sdk_transport(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, with_tools: bool
) -> None:
    settings = _settings(monkeypatch, anthropic="sk-ant-x")
    settings.llm_provider_prompt_caching = enabled
    model = build_chat_model(settings, model_name="other-model")
    assert isinstance(model, ChatAnthropic)
    requests = []
    capture = InvocationCapture()

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "other-model",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    @tool
    def lookup() -> str:
        """Look up a resource."""
        return "ok"

    runnable = model.bind_tools([lookup]) if with_tools else model
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        model.__dict__["_async_client"] = AsyncAnthropic(api_key="sk-ant-x", http_client=client)
        await runnable.ainvoke([HumanMessage(content="test")], config={"callbacks": [capture]})
    assert requests[0]["model"] == "other-model"
    assert capture.params["model"] == "other-model"
    assert ("tools" in requests[0]) is with_tools
    if enabled:
        assert requests[0]["cache_control"] == {"type": "ephemeral"}
    else:
        assert "cache_control" not in requests[0]


async def test_openai_request_and_callback_model_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(monkeypatch, provider="openai", openai="sk-openai-x")
    settings.llm_provider_prompt_caching = True
    model = build_chat_model(settings, model_name="other-model")
    assert isinstance(model, ChatOpenAI)
    requests = []
    capture = InvocationCapture()

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_test",
                "object": "chat.completion",
                "created": 0,
                "model": "other-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        sdk = AsyncOpenAI(api_key="sk-openai-x", http_client=client)
        model.async_client = sdk.chat.completions
        await model.ainvoke([HumanMessage(content="test")], config={"callbacks": [capture]})
    assert requests[0]["model"] == "other-model"
    assert "cache_control" not in requests[0]
    assert capture.params["model"] == capture.params["model_name"] == "other-model"
