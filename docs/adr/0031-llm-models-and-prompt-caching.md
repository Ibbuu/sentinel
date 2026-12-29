# ADR 0031: Per-node models and provider-managed prompt caching

Status: Accepted (local implementation; provider validation pending)

## Context

Different investigation nodes may benefit from different cost and capability
trade-offs. Budget estimates must not silently price one model as another.
Providers can reuse prompt prefixes, but may retain incident content.

## Decision

The deployment selects one provider and default model as before. Operators may
override the model independently for planner, Kubernetes, risk and RCA nodes
within that provider. If budget accounting is enabled, every selected distinct
model requires operator-supplied input and output prices; optional cache prices
must be supplied to estimate calls that report those token categories. Ledger
entries use model identity from the invocation metadata and the matching
configured prices. Missing, conflicting or unconfigured model metadata is
unpriced rather than using the default model's prices.

Anthropic provider-managed ephemeral prefix caching is explicitly opt-in. The
request uses the provider's automatic top-level cache control, including for
tool-bound calls. OpenAI may cache eligible prefixes automatically regardless of
the setting. Sentinel does not implement a local prompt or response cache.

## Consequences

Providers determine cache eligibility, hits, retention and pricing. A cached
prefix may include tool definitions, instructions and incident messages; use
is governed by the customer's provider agreement. Operators must assess data
handling and configure accurate current prices. The Anthropic default
ephemeral retention is normally five minutes, not a Sentinel-enforced limit.
Disabling the setting cannot guarantee provider caching is disabled.

Provider compatibility and billing remain unverified against live services.
SDK retries and missing metadata can leave estimates incomplete. Existing
budget and admission controls remain warnings and best-effort governance, not
spending or provider-side quota enforcement.
