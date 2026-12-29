"""LLM provider factory (ADR 0001, ADR 0010).

The graph is provider-agnostic — every node takes a langchain ``BaseChatModel``.
This is the *single* place a concrete provider is constructed, selected by
``settings.llm_provider``. Provider libraries are imported lazily, so only the
selected provider's package needs importing at runtime, and the API key is
validated here (not in config) so switching providers doesn't demand the
other's key.
"""

from langchain_core.language_models import BaseChatModel
from pydantic import SecretStr

from sentinel.config import Settings


class LLMConfigError(RuntimeError):
    """The selected LLM provider is missing its API key or is unknown."""


#: Transient LLM failures — rate limits (429) and 5xx — are the rule, not the
#: exception, under real concurrency: a live run with several simultaneous
#: incidents hit gpt-4o's per-minute token limit and, with no retry, stranded
#: the incidents. Both provider SDKs retry with exponential backoff honoring the
#: server's Retry-After, so a generous count rides out a rate-limit window rather
#: than failing the node (ADR 0012).
_MAX_RETRIES = 6


def build_chat_model(settings: Settings, model_name: str | None = None) -> BaseChatModel:
    """Construct the chat model for ``settings.llm_provider``."""
    if settings.llm_provider == "openai":
        if not settings.openai_api_key:
            raise LLMConfigError("llm_provider=openai but OPENAI_API_KEY is not set")
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model_name or settings.openai_model,
            api_key=SecretStr(settings.openai_api_key),
            timeout=60.0,
            max_retries=_MAX_RETRIES,
        )

    # anthropic (the default)
    if not settings.anthropic_api_key:
        raise LLMConfigError("llm_provider=anthropic but ANTHROPIC_API_KEY is not set")
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(
        model_name=model_name or settings.anthropic_model,
        api_key=SecretStr(settings.anthropic_api_key),
        max_tokens_to_sample=1024,
        timeout=60.0,
        stop=None,
        max_retries=_MAX_RETRIES,
        model_kwargs=(
            {"cache_control": {"type": "ephemeral"}} if settings.llm_provider_prompt_caching else {}
        ),
    )
