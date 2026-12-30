# Architecture Decision Records

Each ADR captures one significant technical decision, why we made it, what
we considered, and what the consequences are. New decisions get a new file
(`NNNN-short-title.md`) — never edit an accepted one; supersede it with a
new one instead.

| # | Title | Status |
|---|---|---|
| [0001](0001-langgraph-and-claude.md) | LangGraph as orchestration, Claude as default model | Accepted |
| [0002](0002-eks-access-entries.md) | EKS access entries (not aws-auth ConfigMap) | Accepted |
| [0003](0003-kubernetes-mcp-server.md) | Kubernetes MCP server: `containers/kubernetes-mcp-server` | Accepted |
| [0004](0004-incident-data-model.md) | Incident data model in Postgres | Accepted |
| [0005](0005-incident-tooling-integration-strategy.md) | Incident tooling integration strategy | Accepted |
| [0006](0006-approval-interrupt-mechanics.md) | Human-approval interrupt mechanics (Phase 1 CLI, dashboard in Phase 7) | Accepted |
| [0007](0007-ingestion-idempotency-and-resume-flag.md) | Ingestion idempotency (fingerprint dedup) and the resume-scan flag | Accepted |
| [0008](0008-alert-webhook-auth.md) | Machine-webhook authentication for the alerts ingress (bearer token) | Accepted |
| [0009](0009-rds-managed-password-rotation.md) | RDS master password: AWS-managed with automatic rotation | Accepted |
| [0010](0010-llm-provider-selection.md) | Config-selectable LLM provider (Anthropic or OpenAI) | Accepted |
| [0011](0011-agent-grounding.md) | Agent grounding: evidence content, context anchoring, quality eval | Accepted |
| [0012](0012-production-hardening-from-fault-testing.md) | Production hardening from live fault testing (honest verification, resilience) | Accepted |
| [0013](0013-intelligent-remediation.md) | Intelligent remediation: diagnose, remediate-or-recommend, capped loop, SRE-scope RBAC | Accepted |
| [0014](0014-product-pivot-and-north-star.md) | Product pivot: portfolio demo → sellable product; North Star + launch re-sequencing | Accepted |
| [0015](0015-deployment-model.md) | Deployment model: self-hosted in customer cluster (SHIC) | Accepted |
| [0016](0016-customer-segment.md) | Customer segment: mid-market primary | Accepted |
| [0017](0017-auth-and-tenancy.md) | Authentication, operator RBAC, tenancy enforcement | Accepted |
| [0018](0018-active-standby-execution.md) | Active–standby incident execution | Accepted (deployed validation pending) |
| [0019](0019-durable-incident-starts.md) | Durable incident-start dispatch | Accepted |
| [0020](0020-durable-approval-dispatch.md) | Durable approval submission and dispatch | Accepted |
| [0021](0021-remediation-intent.md) | Durable remediation intent and unknown outcomes | Accepted |
| [0022](0022-postgres-leadership.md) | Postgres advisory-lock leadership | Accepted (runtime integration in ADR 0024) |
| [0023](0023-remediation-write-gate.md) | Durable remediation write gate | Accepted (takeover integration in ADR 0024) |
| [0024](0024-fenced-leadership-runtime.md) | Fenced leader runtime and conservative acquisition | Accepted (deployed validation pending) |
| [0025](0025-automated-maintenance-upgrades.md) | Externally orchestrated maintenance upgrades | Accepted (prototype implemented; deployed validation pending) |
| [0026](0026-recommendation-only-remediation.md) | Recommendation-only remediation pending safety guarantees | Accepted (local implementation; deployed validation pending) |
| [0027](0027-metadata-only-tracing.md) | Customer-managed, metadata-only LangSmith tracing | Accepted (local implementation; deployed validation pending) |
| [0028](0028-initial-self-observability-slos.md) | Initial self-observability SLO indicators | Accepted (local implementation; deployed validation pending) |
| [0029](0029-estimated-llm-budget.md) | Warn-only estimated LLM budget | Accepted (local implementation; deployed validation pending) |
| [0030](0030-llm-admission.md) | Shared LLM admission limits | Accepted (local implementation; deployed validation pending) |
| [0031](0031-llm-models-and-prompt-caching.md) | Per-node models and provider-managed prompt caching | Accepted (local implementation; provider validation pending) |
| [0032](0032-recommendation-only-mcp-credentials.md) | Recommendation-only Kubernetes MCP credentials | Accepted (local implementation; deployed validation pending) |
| [0033](0033-audit-integrity-boundary.md) | Independently checkpointed audit trail | Accepted (opt-in runtime implementation; deployed validation pending) |
| [0034](0034-independent-critic-and-golden-evals.md) | Independent Critic and golden evaluation gate | Accepted (local implementation; live-provider validation pending) |
| [0035](0035-application-runtime-evidence.md) | Monitoring, logging and correlation evidence | Accepted (local implementation; Grafana/MCP deployment pending) |
| [0036](0036-p3-recommendation-only-action-breadth.md) | P3 recommendation-only action breadth | Accepted (local implementation; external MCP validation pending) |
