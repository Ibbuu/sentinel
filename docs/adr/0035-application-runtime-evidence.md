# ADR 0035: Monitoring, Logging and Correlation Evidence

Status: Accepted (local implementation; Grafana/MCP deployment pending)

## Context

Pod-state evidence can prove Kubernetes status but cannot show application
latency, error rates, saturation or application exception patterns. P2 needs
bounded runtime evidence before a risk assessment or RCA.

## Decision

Add monitoring, logging and correlation nodes between Kubernetes evidence
collection and risk assessment. Each source writes tenant-scoped evidence and a
typed event in the same transaction. Runtime evidence payloads are bounded,
pointer-based and contain no raw secrets or prompt/response blobs.

Use an HTTP evidence provider as a local fallback and define an MCP-compatible
Grafana boundary for deployed environments. Live Grafana, Prometheus, Loki,
Tempo, MCP and cluster routing remain deployment work. The Docker synthetic
provider is test-only and must not satisfy a production deployment.

Correlation reports monitoring/logging agreement, but never claims root cause
without Kubernetes or human-grounded evidence. A missing runtime provider
preserves existing Kubernetes-only behavior.

## Consequences

P2 evidence adds latency and bounded payload limits. It cannot prove application
health alone. Synthetic stack tests prove interfaces and correlation logic,
not real Grafana or MCP behavior.
