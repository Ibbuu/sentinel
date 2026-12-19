# Project Sentinel

Sentinel is the autonomous SRE a team trusts to run on its production
Kubernetes. It detects, diagnoses, and — wherever it is safe and reviewable —
**resolves** operational incidents across the application and infrastructure
stack like a senior engineer, and hands back a precise recommendation for the
rest. Every action is grounded in real evidence, least-privilege,
human-approvable, reversible, and audited. **Trust is the product.**

## Status

**Phase 1 core: built and proven live.** The full Supervisor → Planner →
Kubernetes → Risk & Approval → Automation → Verification → RCA chain runs
against real EKS via the Kubernetes MCP servers, with human-approval
interrupt/resume and the event catalog in Postgres. During live fault testing
the remediation was advanced well past the original walking skeleton
(ADRs 0011–0013): the agent diagnoses and either applies the appropriate fix or
recommends a human one, retries under a capped loop, verifies honestly, and is
resilient to transient failures. Validated 6/6 on a live end-to-end acceptance
run, then torn down to $0.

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
loopback. It also exercises headless device authorization with Keycloak, using
an HTTP test client and a prefilled verification URL. The API's incident
runtime is replaced with a database-backed test runtime; the agent graph and
live cluster are not exercised.

### P0a verification still open

- Verify login, refresh, revocation, group mapping, and headless behavior with
  the chosen real OIDC provider; other providers have not been validated.
  The local Keycloak device test does not exercise manual code entry in a
  real browser. An automated attempt to submit Keycloak's code-entry form
  returned HTTP 401; determine whether this is a test-client limitation or a
  provider/configuration issue. The copy-paste callback fallback has only
  mocked coverage.
- Once a deployment exists, verify the **actual application database role**
  is not a superuser, cannot bypass RLS (including through inherited roles),
  and is subject to the expected tenant policies. Local RLS tests use a
  deliberately restricted role; the acceptance runbook's RDS master-user
  connection is not evidence that the deployed application role is safe.
- Run the authenticated CLI and API against the actual deployment and tenant,
  including permission-denial and isolation checks, with explicit account and
  environment confirmation before accessing AWS.
- Confirm the RLS CI step on GitHub. The local Keycloak test is opt-in and is
  not currently a CI gate.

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
