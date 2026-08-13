# ADR 0008 — Machine-webhook authentication for the alerts ingress

**Status:** Accepted (Phase 1, chunk 6)
**Date:** 2026-08

## Context

Design §7 says *every* `/v1` route requires the `X-Sentinel-Operator` header.
That is right for the operator-facing routes (incidents, approvals — a human,
via the CLI or dashboard). It is **wrong for `POST /v1/alerts/alertmanager`**:
that caller is Alertmanager, a machine, and Alertmanager's `webhookConfigs`
has no way to attach an arbitrary `X-Sentinel-Operator` header. It *does*
support `httpConfig.authorization` — a bearer token. Chunk 5 shipped the
alerts route behind the operator header; the acceptance run surfaced that it
can never be driven by a real Alertmanager that way.

## Decision

**The `/v1/alerts/*` routes authenticate with a shared bearer token, not the
operator header.**

- A new setting `SENTINEL_ALERT_WEBHOOK_TOKEN` holds the token. Alertmanager
  sends `Authorization: Bearer <token>` via its `httpConfig.authorization`;
  the `alert_webhook_auth` dependency validates it with a constant-time
  compare.
- **Fail closed.** If the token is not configured, the alerts ingress returns
  `503` — alerts never arrive unauthenticated. A wrong/absent token returns
  `401`. (The operator routes are unchanged: missing operator header → `422`.)
- The token is a deployment secret sourced from AWS Secrets Manager into the
  process environment, never committed — same handling as the Slack webhook
  URL (ADR 0007).

This is the smallest change that fits the two different callers: humans carry
an identity header for audit (`decided_by` / `reported_by`); machines carry a
shared secret. Per-source API keys and real OIDC for operators are Phase 7,
when the dashboard brings a real identity provider.

## Consequences

- `design §7` is amended: "all routes require the operator header" now reads
  "operator routes require the operator header; the alerts webhook uses the
  bearer token (ADR 0008)."
- `k8s/observability/` — the `AlertmanagerConfig` sets
  `httpConfig.authorization` referencing a Secret holding the token. This
  resolves the third blocker that README flagged.
- Tests: the API integration suite asserts `401` without/with a wrong token
  and `202` with the right one; the `-m e2e` tier reads
  `SENTINEL_ALERT_WEBHOOK_TOKEN`.
- No change to the operator routes, the graph, or the ingest pipeline — this
  is purely how the alerts edge is authenticated.

## References

- Design §7 (API surface + auth), §9 (acceptance run — the alert path).
- ADR 0006 (operator header for the CLI/API), ADR 0007 (webhook ingestion).
- Prometheus Alertmanager `http_config.authorization` (bearer credentials).
