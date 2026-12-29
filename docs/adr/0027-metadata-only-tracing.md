# ADR 0027 — Customer-managed, metadata-only LangSmith tracing

**Status:** Accepted (local implementation; deployed validation pending)

## Context

P0b requires LangSmith observability, but automatic LangChain tracing can
capture incident data, prompts, tool results, exceptions, and credentials.
Sentinel is deployed inside the customer's boundary (ADR 0015). A trace backend
must not be a reason to block incident handling.

## Decision

- Support an explicitly configured customer-managed LangSmith endpoint.
  Tracing is disabled unless an endpoint, API key, project, and sampling rate
  are all configured. The operator is responsible for verifying endpoint
  ownership, TLS, access controls, retention, and any network path.
- Suppress automatic LangSmith tracing in production graph invocations and
  checkpoint reads. Export only a synthetic run ID, fixed run name and type,
  configured project, timestamps, empty inputs, and a bounded outcome. The
  SDK sends authentication and protocol headers to the configured endpoint.
  No incident or tenant identifier, prompts, outputs, tool data, exception
  text, or runtime environment metadata is intentionally included.
- Sampling is operator-configured. Export uses a bounded in-process queue and
  does not block incident handling. Queue overflow and failed exports are
  reported through metrics and logs. Shutdown attempts a bounded flush; queued
  records can be lost and an in-flight outcome can be unknown.
- Do not use ambient proxy settings or follow HTTP redirects for trace export.
  Operators must supply an endpoint directly reachable over verified HTTPS.

## Consequences

- These run summaries provide timing and outcome visibility, not node-level
  debugging, correlation with individual incidents, an audit trail, or proof
  of full production LangSmith observability.
- Customer-managed LangSmith has licensing and operational costs. Langfuse
  remains an alternative to evaluate separately; it is not introduced here.
- Local payload tests do not prove the configured endpoint is customer-managed
  or that a deployed backend receives, retains, and protects data correctly.
  Production use requires independent deployed validation.
