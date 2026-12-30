# Project Sentinel

Sentinel is the autonomous SRE a team trusts to run on its production
Kubernetes. It detects, diagnoses, and — wherever it is safe and reviewable —
**resolves** operational incidents across the application and infrastructure
stack like a senior engineer, and hands back a precise recommendation for the
rest. Every action is grounded in real evidence, least-privilege,
human-approvable, reversible, and audited. **Trust is the product.**

## Status

**Current action policy: recommendation-only.** The graph recommends
remediation rather than executing direct Kubernetes writes. Older pending
approvals remain subject to recovery and reconciliation, but their resumed
actions are not executed by the new graph. The transition has local tests but
has not been validated in a deployed environment; see
[ADR 0026](docs/adr/0026-recommendation-only-remediation.md).

**Phase 1 historical validation:** the full Supervisor → Planner →
Kubernetes → Risk & Approval → Automation → Verification → RCA chain ran
against real EKS via the Kubernetes MCP servers, with human-approval
interrupt/resume and the event catalog in Postgres. During live fault testing
the remediation was advanced well past the original walking skeleton
(ADRs 0011–0013): the agent diagnosed and either applied a fix or
recommended a human one, retried under a capped loop, and verified recovery.
It passed 6/6 scenarios on a live end-to-end acceptance
run, then torn down to $0. That run predates the current recommendation-only
policy and HA changes and does not validate them.

**Two Phase-1 acceptance items remain open** (see `docs/phase-1/design.md` §9):
a live Alertmanager rule firing into the webhook, and a live Slack approval
notification (both currently synthetic/unexercised).

**Product pivot underway.** This is now being built as a real, sellable product,
not a demo. The current core is a strong, validated foundation but **not yet
production-ready as a product** — the launch-sequenced roadmap starts with
**P0 — Product Foundation** (real auth, enforced multi-tenancy, HA deployment,
credential security, cost/observability). See the North Star and roadmap below.

## CLI authentication

Configure `SENTINEL_API_URL`, `SENTINEL_OIDC_ISSUER`, and
`SENTINEL_OIDC_CLIENT_ID`, then run `sentinel login`. The CLI uses OIDC
authorization code with PKCE and a loopback callback. If it cannot open a
browser, it uses device authorization when advertised, or prints a URL and
accepts the callback URL. Register `http://127.0.0.1:<port>/callback` with a
dynamic port as permitted by the provider. The provider must issue a signed
JWT access token whose audience and group claims match the API's
`SENTINEL_OIDC_AUDIENCE`, `SENTINEL_OIDC_GROUPS_CLAIM`, and role group
settings. `SENTINEL_OIDC_SCOPE` can override the requested scopes. OIDC and
API URLs must use HTTPS except on loopback, to protect tokens in transit.

Tokens are stored in `~/.config/sentinel/tokens.json` (or under
`XDG_CONFIG_HOME`) on Unix with mode `0600`; Windows uses
`%LOCALAPPDATA%\sentinel\tokens.json` with an ACL restricted to the current
user for newly saved tokens. If an earlier CLI version saved tokens without
these protections, log out and log in again. `sentinel logout` removes local
tokens and requests refresh-token revocation when the provider supports it. A
revocation failure is reported even though the local tokens are removed.
`sentinel whoami` displays unverified token claims for convenience;
authorization is determined by the API. `sentinel doctor` checks discovery,
cached-token availability, API health, and authenticated viewer-level access;
it reports the API-validated subject and effective role.

CLI processes sharing a token file coordinate refresh, logout, and token saves
using a lock file alongside it. If the provider rotates a token but the response
or local save fails, logging in again may still be necessary.

The local Keycloak compatibility test requires Docker and is opt-in:
`cd agents` then `pytest -m oidc`. It creates disposable Keycloak and Postgres
containers and exercises the real CLI and Sentinel API using test-only HTTP on
loopback. It also exercises headless device authorization (manual code entry
and a prefilled URL) and the copy-paste callback fallback with an HTTP test
client. Manual device-code entry was additionally exercised in a browser
against the local provider. The API's incident runtime is replaced with a
database-backed test runtime; the agent graph and live cluster are not
exercised.

### P0a verification still open

- Verify login, refresh, revocation, group mapping, and headless behavior with
  the chosen real OIDC provider; other providers have not been validated.
- Once a deployment exists, verify the **actual application database role**
  is not a superuser, cannot bypass RLS (including through inherited roles),
  and is subject to the expected tenant policies. Local RLS tests use a
  deliberately restricted role; the acceptance runbook's RDS master-user
  connection is not evidence that the deployed application role is safe.
- Run the authenticated CLI and API against the actual deployment and tenant,
  including permission-denial and isolation checks, with explicit account and
  environment confirmation before accessing AWS.
- The RLS CI step has passed on GitHub. The local Keycloak test is opt-in and
  is not currently a CI gate.

### P0b in progress

Incident starts and approval submissions are persisted before dispatch.
Unclaimed starts can be recovered; submitted approval decisions left
undispatched at restart require admin confirmation. A start or approval resume
already claimed when a process fails is not automatically replayed.
Remediation intents are recorded before writes; uncertain outcomes escalate
without automatic retry and pause a durable tenant write gate. Admins can use
`sentinel write-gate status`, `pause`, `reconcile`, and `unpause` to inspect
and manage it; mutation commands require `--justification`. Approved decisions
held during a pause require individual renewed review after unpause.
Leader election now fences database and checkpoint transactions and pauses
writes on **every** leadership acquisition, including clean restarts.
An admin must reconcile the previous executor and external requests before
unpausing. Local process and Postgres tests pass, but **deployed HA is not yet
validated**. Do not mix this runtime with older versions; all replicas must
use the same tenant and authoritative Postgres with a direct or session-pooled
leadership connection. Stop all executors before downgrading migration 0011 or
restoring an older backup, which can reuse an epoch. Follow
[ADR 0019](docs/adr/0019-durable-incident-starts.md) and
[ADR 0020](docs/adr/0020-durable-approval-dispatch.md) and
[ADR 0021](docs/adr/0021-remediation-intent.md) and
[ADR 0023](docs/adr/0023-remediation-write-gate.md) and
[ADR 0024](docs/adr/0024-fenced-leadership-runtime.md) for migration,
rollback and recovery precautions.
The experimental externally orchestrated maintenance-upgrade policy is recorded
in [ADR 0025](docs/adr/0025-automated-maintenance-upgrades.md) and its
[runbook](docs/maintenance-upgrades.md). It has not been cluster-validated.

### Runtime logging

The API configures its structlog events as JSON on stdout at startup.
`SENTINEL_LOG_LEVEL` accepts `TRACE`, `DEBUG`, `INFO` (the default), `WARNING`,
`ERROR`, or `CRITICAL`; `TRACE` enables structlog's lowest level, `DEBUG`.
Uvicorn and standard-library logs use their own formatting and are not
guaranteed to be JSON. Logs can contain diagnostic details: restrict access
and apply the deployment's retention policy. This is not yet a metrics,
alerting, or production tracing solution.

### Experimental per-pod metrics and self-alerts

Metrics are disabled by default. To enable them, provision a Secret containing
a randomly generated bearer token of at least 32 characters and set
`secrets.metrics.name` and, if needed, `secrets.metrics.key` in the chart.
Both leader and standby expose `GET /metrics` only to a bearer-token holder.
Scrape each pod directly: the existing Service deliberately excludes the
unready standby.

**The endpoint itself is HTTP, not TLS.** A bearer token alone does not protect
it in transit. Do not enable remote scraping unless the deployment separately
provides authenticated encrypted transport (for example, a verified mTLS
mesh), restricts pod traffic to authorized scrapers, and protects and rotates
the Secret. The runtime chart does not configure or verify those controls and
does not install a PodMonitor.

Signals cover active-leader admission, background graph execution and failures,
detected leadership loss/session failures, relay transaction failures, and
committed delivery outcomes. Graph run metrics count execution started by the
process, active runs, and durations by completed, failed, or cancelled outcome;
duration includes failure handling. A completed graph invocation may have
paused for human input and does not mean an incident was resolved. Tasks
cancelled before they start are not counted. Metrics have no incident, tenant,
or resource labels; they are process-local and reset on restart. They do not
measure queue depth or historical totals, and are not an SLO, an audit trail,
or proof of recovery.

The separate [`k8s/sentinel-alerts`](k8s/sentinel-alerts) chart optionally
renders Prometheus Operator rules without changing the runtime chart or its
maintenance protocol. It does not configure scraping, install a monitoring
stack, or define an Alertmanager receiver. Route the alerts through an
independently operated Alertmanager, not back into Sentinel.

Installing that chart requires explicit values for `job`, `targetNamespace`,
`ruleLabels`, `severity`, `window`, `pending`, `expectedTargets`,
`graphFailures`, `relayFailures`, `deadLetters`, `leadershipFailures`,
`traceExportFailures`, and `traceDropped`.
`ruleLabels` must match the Prometheus Operator's rule selector. The `job` and
`namespace` labels must uniquely select this deployment's direct per-pod
scrapes, including the unready standby; each pod must be scraped once. Verify
the actual labels and encrypted transport before enabling the rules.
`window` and `pending` accept a positive integer followed by one of `ms`, `s`,
`m`, `h`, `d`, or `w`. The six failure values are minimum counts in that
window; choose all counts, durations, severity, and expected target count for
the deployment. Pending applies to every rule, so a failure threshold must
remain met throughout that period. These are operator choices, not SLO targets.

The rules detect insufficient successful scrapes, no observed leader, multiple
observed leaders, graph failures, relay failures, dead letters, leadership
session failures, and trace export failures or drops. Missing leader data also
fires the no-leader rule; a scrape
or monitoring failure is not proof of leadership loss. Counters are
process-local: restarts, insufficient samples, scrape gaps, short-lived
processes, and Prometheus `increase` extrapolation can hide or approximate
events. Rules continue to evaluate during planned stops and upgrades; operators
must manage maintenance silences independently. A failed Prometheus or
Alertmanager cannot reliably alert on itself. Independently validate collection,
routing, monitoring-system health, and alert delivery before relying on them.
Production scraping, alert thresholds, SLOs, and deployed validation remain
open.

#### Experimental SLO rules

The alert chart also has separately opt-in SLO rules (`slo.enabled: true`).
Operators must supply `slo.graphWindow`, `slo.graphTarget`,
`slo.graphMinimum`, `slo.probeJob`, `slo.probeInstance`, `slo.probeWindow`,
`slo.probeTarget`, and `slo.probeMinimumSamples`. Targets are decimal fractions
greater than 0 and at most 1, not percentages. Windows use the duration format
above; SLO alerts use the chart's configured `pending` and `severity`. There
are no default objectives.

The graph SLI is estimated completed invocations divided by completed plus
failed invocations in the window. Cancelled invocations are excluded and remain
visible separately. This measures graph execution, not incident resolution.
Prometheus `increase` can extrapolate fractional counts; the ratio is emitted
only when the estimated denominator reaches `slo.graphMinimum`. Low traffic
or missing graph data produces no ratio, not a success or a breach; monitor
scrape health separately.

The availability SLI averages `probe_success` samples in the probe window.
Configure an independent blackbox probe through the external customer-facing
route, with a meaningful success criterion (for example the active API's
`/readyz`); the chart does not install or configure the probe. The supplied
probe job and instance must uniquely select **one** time series, and that
series must be the standard binary 0/1 `probe_success`. A missing, stale,
ambiguous, NaN, out-of-range, or insufficiently sampled probe suppresses the
ratio and raises `SentinelSLOProbeDataInvalid` after the configured pending
period. Changes in probe labels within the window may temporarily make the
series ambiguous.

`slo.probeMinimumSamples` is a coverage floor, not a substitute for validating
the probe interval. Prometheus weights samples equally and excludes missing
intervals; a floor below the expected number of scrapes can overstate
availability. Staleness and data-loss detection depend on Prometheus itself
remaining healthy. These rolling-window rules are not a contractual uptime
guarantee, do not implement error-budget burn-rate alerting, and have not been
validated against a deployed monitoring stack. A readiness probe does not
prove that authentication, alert ingestion, or incident handling succeeds.

### Experimental LLM usage and budget warnings

[ADR 0029](docs/adr/0029-estimated-llm-budget.md) describes the opt-in,
warn-only accounting. Set `config.llmBudget.enabled: true`, then set the
string values `monthlyTokenLimit`, `monthlyUsdLimit`, `warningFraction`,
`inputPrice`, and `outputPrice`. Prices are USD per million tokens for the
default model; cache pricing can be supplied separately using `cacheReadPrice`
and `cacheCreationPrice`. Set `config.llmProvider` and the corresponding
`config.anthropicModel` or `config.openaiModel` to the model being used.
`warningFraction` is greater than 0 and at most 1; warnings begin at the
configured fraction of either monthly limit. Calls are **never blocked**.

Optional `config.llmNodeModels` entries select models for `planner`,
`kubernetes`, `risk`, and `rca` within the configured provider; unspecified
nodes use the default model. With budgeting enabled, each distinct non-default
model needs its own prices in `config.llmModelPrices`. For example:

```yaml
config:
  llmNodeModels:
    planner: example-model
  llmModelPrices:
    example-model:
      input_per_million: "3"
      output_per_million: "12"
      cache_read_per_million: "0.3"
      cache_creation_per_million: "3.75"
```

Prices are operator-supplied USD per million tokens, not automatically
discovered; update them when provider prices change. Use `llmBudget` prices
for the default model, not a duplicate entry in `llmModelPrices`. Cache prices
are optional, but calls with unpriced cache usage remain unpriced. The
corresponding environment settings `SENTINEL_LLM_NODE_MODELS` and
`SENTINEL_LLM_MODEL_PRICES` accept JSON objects. See
[ADR 0031](docs/adr/0031-llm-models-and-prompt-caching.md).

`config.llmProviderPromptCaching: true` requests Anthropic's provider-managed
ephemeral prompt cache (normally five minutes); it does not cache final answers
in Sentinel. OpenAI may automatically cache eligible prefixes regardless of
this setting. Caching support, minimum prefix length, hits, retention and
billing depend on the provider and model. Eligible prefixes can contain tools,
instructions, and incident messages: provider retention and use are governed by
the customer's provider agreement. Review that agreement and provider
configuration before use; this setting does not guarantee caching is disabled.

The authenticated viewer route `GET /v1/llm-usage` returns observed usage for
the current UTC month, counts of pending, unknown, and unpriced calls, estimated
USD, limits, and warning states. Calls are assigned to the month they started.
Changing prices affects new calls only; each entry retains the prices in force
at its start. Usage may be absent or unpriced if provider metadata is missing,
inconsistent, unsupported, or lacks a configured cache price. A newly elected
leader marks older pending calls unknown. The ledger contains metadata, not
prompts or model responses, and has no automatic retention policy.
Missing, conflicting, or unconfigured invocation model metadata is unpriced;
the default model's price is never substituted for another model.

Metrics are refreshed approximately every 15 seconds on the active leader.
Set `llmBudget.enabled: true` in the **separate alert chart** to enable budget
warning, uncertain usage, stale/missing snapshots, and accounting-failure
alerts. Configure `llmBudget.snapshotMaxAge` in seconds and
`llmBudget.accountingFailures` as an operator-chosen count in the chart's
existing window; the standard pending period applies. These rules require the
direct per-pod scrapes and independent Alertmanager described above. Pending
model calls normally contribute to the uncertainty gauge until they finish.

**Estimates are neither a spending cap nor an invoice.** SDK retries can hide
billable attempts, interrupted calls and failed ledger writes can be
unobservable, and configured prices can be wrong or outdated. A clean-looking
snapshot cannot prove all usage was recorded; reconcile with provider billing.
Scrape gaps or process restarts can hide accounting-failure counters, and
missing/stale snapshots do not establish budget health. The chart and API do
not configure provider budgets, enforce spend, or validate live alert delivery.
Real-provider and deployed-environment tests remain outstanding.

#### Experimental LLM rate admission

[ADR 0030](docs/adr/0030-llm-admission.md) describes the separate, opt-in rate
limiter. Set `config.llmRateLimit.enabled: true`, then set positive
`requestsPerMinute`, `maxConcurrent`, and `waitSeconds` values. Admission
counts model-call starts in a rolling 60-second window and limits concurrent
calls across the deployment. If saturated, an invocation waits up to the
configured limit and then fails explicitly; existing node error handling
applies. The RCA sink continues to use its documented fallback on failure.

Permits are tenant-isolated, epoch-fenced, and renewed while a call is active.
They expire after 60 seconds without renewal, including after process death.
Database unavailability or an admission-state timeout **fails open**, increments
a failure counter, and logs without exposing incident contents. A confirmed
stale leader does not fail open. Set `llmRateLimit.enabled: true` in the
separate alert chart to alert on state failures and admission timeouts; choose
`llmRateLimit.stateFailures` and `llmRateLimit.timeouts` for its existing
window and pending duration.

These are best-effort limits: a failed state operation, failed lease renewal,
SDK-internal retries, or provider requests already in flight during failover
can exceed them. Counters can be lost across restarts or scrape gaps. They are
not provider-side quotas or guarantees and require independent monitoring.
Deployed failover and real-provider validation remain outstanding.

### Experimental metadata-only tracing

[ADR 0027](docs/adr/0027-metadata-only-tracing.md) records the opt-in
customer-managed LangSmith integration. Set `config.tracing.endpoint` to the
verified customer-managed HTTPS API endpoint, `config.tracing.project` to a
non-sensitive project name, `config.tracing.samplingRate` to an explicit value
greater than 0 and at most 1, and `secrets.tracing.name` to an existing Secret
containing the API key (default key: `api-key`). All four are required together.
The deployment owner must verify endpoint ownership, certificate trust, access
controls, retention, and network protections. The application cannot prove that
an endpoint is customer-managed; its exporter does not use ambient proxies or
follow redirects. It uses the Python Requests default certificate trust bundle;
the chart does not yet configure a custom CA bundle or proxy.

Sentinel disables automatic LangSmith tracing for production graph invocations
and checkpoint reads, even if ambient LangSmith tracing variables are set.
Instead it samples run summaries containing a synthetic run ID, fixed run
name/type, configured project, timestamps, empty inputs, and a bounded outcome.
The SDK sends the API key and protocol headers to authenticate requests.
Incident identifiers, tenant IDs, prompts, tool results, graph outputs,
exception text, and runtime environment metadata are not intentionally sent.
Do not put sensitive data in the endpoint URL or project name.

Trace export is best effort and must not interrupt incident handling. A bounded
queue drops records if full; `sentinel_trace_records_dropped_total` counts
queued records discarded on overflow or shutdown, and
`sentinel_trace_export_failures_total` counts failed export attempts. Shutdown
waits briefly for the queue; an in-flight request may have an unknown outcome.
These summaries are not node-level traces or an audit record. Actual delivery,
privacy, retention, and backend compatibility have not been verified against a
deployed LangSmith instance, and full production tracing remains open.

### Runtime image (local build)

From the repository root, build the runtime image with
`docker build -t sentinel:local agents`. It runs as UID/GID 10001 and includes
the Alembic migrations; do not put credentials in the image. An image is only
a deployment prerequisite: the customer database role, secret provisioning,
cluster routing and live failover validation remain outstanding.
On networks with a private package-index CA, pass a trusted CA bundle only
to the build step with
`docker build --secret id=pip_ca_bundle,src=<ca-bundle.pem> -t sentinel:local agents`.
The bundle must include the roots needed to verify the package index and its
download hosts; it is not installed into the runtime image.

### Helm deployment prototype

The chart under `k8s/sentinel` is a **prototype, not a validated production
procedure**. It renders a stopped workload by default, uses externally
provisioned Secrets and a digest-pinned image, and routes only to ready
leaders. Two replicas require two schedulable nodes. The external maintenance
coordinator and recovery procedure are documented in
[`docs/maintenance-upgrades.md`](docs/maintenance-upgrades.md); they remain
unvalidated in a cluster. Do not use a normal Helm rolling upgrade or enable
replicas as a substitute. Standard
`helm --wait` deployment readiness is unsuitable: the standby is intentionally
unready even when functioning normally.

The chart currently supports only the migration-seeded default tenant. It does
not provision Postgres, OIDC, MCP servers, cloud credentials, Secrets, ingress,
or policies. Actual database role permissions, workload identity, image
pulling, cluster routing, rollout and failover must be verified in an
authorized deployment environment. A local Postgres test exercises takeover
with separate non-superuser migration and application roles, but uses broad
test-only grants, including schema creation; it is not a least-privilege
deployment recipe. Its local rendering tests are
`cd agents` then `pytest sentinel/tests/unit/test_helm_chart.py`; Helm must be
on `PATH` or specified by `SENTINEL_HELM`. Tests skip when Helm is unavailable.

The recommendation-only graph uses no write MCP client. The
[MCP installation guide](k8s/mcp-servers/README.md) describes the read-only
server, the separate optional legacy write deployment, and its credential
risks. Upgrading Sentinel does not remove an existing write server or its RBAC.

Approval-decision submissions, resume confirmations, and attachment
registrations now produce events in the same database transaction as their
state change; an event-write failure rolls back that change. A submission is
not proof that an approval was applied, and an attachment registration does
not prove that an upload URL was issued or that an upload succeeded. These
events can contain operator identities, notes, justifications, or filenames.
The existing event store is **not** a tamper-evident audit trail: historical
events may lack these records, other actions still need coverage, and events
are archived and deleted under the existing retention policy. Independent integrity checkpoints are opt-in and fail closed when configured.
[ADR 0033](docs/adr/0033-audit-integrity-boundary.md) documents the boundary.
The runtime initializes an explicitly pre-enrolled stream, reconciles collector
head state, dispatches ordered checkpoints, and records operational events in
the same transaction that emits them. A configured backlog is blocked after the
60-second bound. This prototype is not yet backed by a customer collector,
complete action coverage review, deployed retention or an independent recovery
drill. The ledger migration's downgrade deletes its data; see
[the collector protocol](docs/audit-collector-protocol.md) before any downgrade.

The image includes a maintenance migration preflight that compares the
Postgres server and database reached by separately supplied migration and
runtime credentials, rejects runtime roles able to bypass RLS, and uses the
verified migration connection for Alembic. The migration command by itself
does not stop executors, lock out competing upgrades, verify a backup, or
prove that infrastructure cannot redirect future connections. Use only as
part of the documented, experimental coordinator workflow.

The draft [disaster-recovery runbook](docs/disaster-recovery.md) records
fencing, backup and independent audit-checkpoint requirements. Its local
Postgres snapshot drill is not a production backup or deployed recovery test.
The manual [GHCR promotion workflow](docs/release-promotion.md) separates
validation from reviewer-gated publication and does not deploy customer clusters.
The [local Docker audit collector](docs/audit-collector-local.md) provides a
durable SQLite prototype for checkpoint and recovery tests; it is loopback-only
and is not an independent production audit anchor.
P0c implementation status is recorded in
[P0c verification](docs/p0c-verification.md). Remaining P0c items require
customer cluster, AWS/GHCR, database, OIDC or independently operated collector
validation; repository tests and Docker prototypes do not claim those outcomes.

P1 begins with an independent Critic LangGraph node and an offline golden
evaluation gate. The Critic is fail-closed, bounded to evidence-backed
P2 adds optional monitoring, logging and correlation evidence nodes behind a
bounded runtime-evidence provider. The Docker synthetic service and
[P2 local runbook](docs/p2-evidence-local.md) support local validation; live
Grafana/MCP, Prometheus, Loki, Tempo and cluster routing remain deployment work. The Critic is fail-closed, bounded to evidence-backed

P3 starts a recommendation-only GitOps/Terraform/Database capability registry.
The Docker synthetic provider is for schema and dry-run validation only; live
GitHub, Terraform, database and AWS MCP integrations remain external. The Critic is fail-closed, bounded to evidence-backed
revisions and recorded as a typed event. Live-provider quality, cluster
grounding and the §9 live notification checks remain validation work.

## The design record

Start here to understand the system and where it's going:

- **[North Star](docs/NORTH_STAR.md)** — what Sentinel is and the five principles that govern every decision.
- **[Product roadmap](docs/product-roadmap.md)** — the launch-sequenced plan (P0–P6), open product questions, and the GA gate.
- **[ADR index](docs/adr/README.md)** — every significant decision (0001–0014).
- **[Phase 1 design](docs/phase-1/design.md)** — the implementation contract, updated to match what shipped.
- **[Acceptance runbook](docs/phase-1/acceptance-runbook.md)** — apply → run → destroy for a live acceptance.
- **[Architecture doc](docs/Project_Sentinel_Architecture.docx)** — the master reference. **Being reconciled to the product pivot:** [`docs/architecture-doc-deltas.md`](docs/architecture-doc-deltas.md) supersedes it until it is regenerated.

## Repo layout

```
agents/     Python agent code + tests (unit / integration / e2e / eval tiers).
infra/aws/  Terraform for EKS, VPC, RDS, S3, KMS, networking.
k8s/        Kubernetes manifests: namespaces + Pod Security Admission,
            NetworkPolicies, MCP servers + RBAC, Online Boutique, Chaos Mesh.
docs/       Design record: architecture doc, ADRs, North Star, roadmap.
.github/    CI workflows.
```

## Quality gate (matches `CLAUDE.md` and CI)

**Python (`agents/`):**
```bash
cd agents
ruff check .
ruff format --check .
mypy phase0_raw_tool_calling phase0_first_langgraph_agent sentinel
pytest    # offline tier by default; integration (-m integration, needs Docker),
          # e2e (-m e2e, live + costs money), and eval (-m eval) tiers are opt-in
```

**Terraform (`infra/aws/`):**
```bash
cd infra/aws
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
```

`pre-commit install` wires the same checks into `git commit` locally.

## How to work on this

The build spans two surfaces — a **chat** interface for design decisions and a
**Claude Code** session for implementation. Read
**[docs/working-across-chat-and-claude-code.md](docs/working-across-chat-and-claude-code.md)**
first; Claude Code auto-loads `CLAUDE.md` when started in the repo root.

The Phase 0 learning exercises (raw tool-calling vs. LangGraph) live in
**[agents/README.md](agents/README.md)**.
