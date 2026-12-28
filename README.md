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

### Experimental per-pod metrics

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
the Secret. The chart does not configure or verify those controls and does not
install a PodMonitor or alert rules.

Signals cover active-leader admission, background graph failures, detected
leadership loss/session failures, relay transaction failures, and committed
delivery outcomes. They have no incident, tenant, or resource labels; counters
are process-local and reset on restart. They do not measure queue depth or
historical totals, and are not an SLO, an audit trail, or proof of recovery.
Production scraping, alert thresholds, tracing, and deployed validation remain
open.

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

The image includes a maintenance migration preflight that compares the
Postgres server and database reached by separately supplied migration and
runtime credentials, rejects runtime roles able to bypass RLS, and uses the
verified migration connection for Alembic. The migration command by itself
does not stop executors, lock out competing upgrades, verify a backup, or
prove that infrastructure cannot redirect future connections. Use only as
part of the documented, experimental coordinator workflow.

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
