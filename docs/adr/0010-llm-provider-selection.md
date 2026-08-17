# ADR 0010 — Config-selectable LLM provider (Anthropic or OpenAI)

**Status:** Accepted (Phase 1)
**Date:** 2026-08
**Amends:** ADR 0001 (which set "Claude as the default model")

## Context

ADR 0001 chose Claude via `langchain-anthropic` and made the model
**provider-swappable through the langchain interface** — every graph node
depends only on a generic `BaseChatModel`, with no `anthropic` imports outside
the Phase 0 raw exercise. That decoupling was deliberate, but the concrete
provider was still **hardcoded** at one construction site (`build_runtime`), so
switching meant a code edit, not a config change.

Two things made a runtime selector worth building now: (1) the decoupling — the
expensive part — is already done, so a selector is cheap; and (2) a real need
appeared (an operator unable to fund the Anthropic API wants OpenAI). Building
the abstraction is no longer speculative.

## Decision

**The LLM provider is chosen by config: `SENTINEL_LLM_PROVIDER` ∈
{`anthropic`, `openai`}, default `anthropic`.**

- A single factory, `sentinel.llm.build_chat_model(settings) -> BaseChatModel`,
  is the *only* place a concrete provider is constructed. `build_runtime` calls
  it. Provider SDKs are **imported lazily** inside the factory.
- Each provider has its own key + model setting (`anthropic_api_key` /
  `anthropic_model`, `openai_api_key` / `openai_model`, default `gpt-4o`). The
  keys are now **optional** in config; the factory validates that the
  *selected* provider's key is present, so switching providers doesn't demand
  the other's key. Keys are passed explicitly (pydantic loads `.env` into the
  Settings object, not `os.environ`).
- Both `langchain-anthropic` and `langchain-openai` are dependencies. That is
  the accepted cost of a runtime switch — a small amount of unused install for
  the un-selected provider.

**Prompts are shared, not per-provider.** The existing prompts stay as-is for
both providers (an explicit choice — see Consequences). Per-provider prompt
overrides and structured-output were considered and deferred: they belong with
the evaluation harness (a later phase), which is what tells you whether a
provider's quality actually needs specialising.

## Consequences

- Switching providers is now `SENTINEL_LLM_PROVIDER=openai` + that provider's
  key — no code change. The graph, nodes, MCP integration, and all tests
  (which inject fakes) are unchanged.
- **Quality is not guaranteed identical across providers.** The prompts (JSON
  outputs for planner/risk/RCA) were tuned against Claude; OpenAI may format or
  reason differently. The re-prompt-once + pydantic validation already absorb
  much of that, but confirming parity is an **eval-and-tune** activity, not
  something this wiring guarantees. When a gap is measured, the follow-up is
  per-prompt overrides and/or `with_structured_output` — not shipped here.
- `CLAUDE.md`'s "Claude via langchain-anthropic … no direct anthropic imports
  outside Phase 0" convention generalises: provider SDKs are imported only
  inside `sentinel/llm.py`.

## References

- ADR 0001 (LangGraph orchestration + Claude default — amended here).
- `sentinel/llm.py` (the factory), `sentinel/config.py` (`llm_provider`).
