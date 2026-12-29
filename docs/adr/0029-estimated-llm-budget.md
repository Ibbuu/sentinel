# ADR 0029: Warn-only estimated LLM budget

Status: Accepted (local implementation; deployed validation pending)

## Context

Operators need visibility into model usage and an early budget warning without
preventing incident handling. Provider responses and SDK retries do not expose
all billable activity, so neither a hard cap nor invoice-accurate accounting
can be derived from this data.

## Decision

An opt-in callback records model-call starts and observed usage in a
tenant-isolated Postgres ledger. Each transaction is fenced by the active
leadership epoch. A new leader marks older unfinished calls as unknown.
Finalization is idempotent and conflicting replays are rejected. Calls lacking
usable usage are unknown; recognized token counts with missing cache prices or
unsupported billing details are unpriced. Prices are operator-supplied USD per
million tokens and are captured at call start, including optional distinct
cache read and creation rates.

The configured token and estimated USD budgets use the UTC calendar month in
which the call started. A common operator-defined fraction emits warnings;
model calls are never rejected on budget or accounting failure. A viewer
authenticated API exposes the observed totals and uncertainty. Leader-only
metrics and optional rules for an independently operated Alertmanager expose
warning, uncertainty, stale snapshots, and accounting failures.

No prompts, responses, tool output, incident identifiers, or exception messages
are intentionally recorded by the ledger. Callback logs contain bounded failure
types, not exception text. The configured provider and model names are stored.

## Consequences

The ledger is not a billing system. Hidden SDK retries, model/provider pricing
changes, inaccurate operator prices, response omissions, process interruption,
and accounting write failures can make the estimate incomplete or inaccurate;
the system cannot retrospectively enumerate every lost write. Operators must
reconcile with provider invoices and configure alert delivery and retention.
Unknown and unpriced calls remain explicit and are never silently zero-priced.
The data is not automatically deleted; operators must manage database growth.
Snapshot metrics are periodically refreshed, may be stale, reset on failover,
and are not a substitute for provider billing. Warn-only accounting cannot
guarantee limits or prevent overspend. Real provider behavior, deployed
failover, database role/RLS, scrape, and alert delivery require validation.
