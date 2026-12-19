# Project Sentinel — Product Roadmap (launch-sequenced)

**Status:** Proposed (product pivot, 2026-08-18) — refine before committing to
dates. See `docs/NORTH_STAR.md` and `docs/adr/0014-product-pivot-and-north-star.md`.

This **re-sequences** the portfolio roadmap in the architecture doc (§11) for a
**sellable, multi-customer product**. The portfolio order pushed auth,
multi-tenancy, security, HA, and the dashboard to the end. For a product those
are **entry requirements**, not finishing touches, so they move to the front.
The portfolio phase numbers still exist; this maps them onto product phases.

## Open product questions (gate P0 — each needs an ADR by its deadline)

These are product-shape decisions, not engineering ones, and they gate the P0
build. Each must be resolved in an ADR by its deadline:

- **(a) Customer segment** — enterprise vs. mid-market vs. prosumer. Shapes auth,
  compliance, and pricing. *ADR before P0a ends.*
- **(b) Deployment model** — self-hosted-in-customer-cluster vs.
  SaaS-with-agent-in-customer-cluster. Shapes the entire HA + security design.
  *ADR before P0a ends.*
- **(c) Pricing shape** — per-cluster, per-node, per-incident, or per-token.
  Shapes cost governance and metering. *ADR before P0b ends.*
- **(d) GitOps-for-config decision boundary** — when the agent opens a pull
  request vs. applies a config change directly. Shapes the action model.
  *ADR before P2 ends.*

## Done

- **Phase 0 — Foundations** and **Phase 1 — Walking skeleton**, advanced well
  past the skeleton: intelligent diagnose → remediate-or-recommend, capped loop,
  honest verification, SRE-scoped RBAC, resilience. Proven live (6/6 e2e),
  CI-green. This is the validated **core value**, not yet a product.

## Product phases (proposed order)

### P0 — Product Foundation *(the gate to any paid customer)*
The things without which we cannot sell or safely run for a second customer.
**Split into three sub-floors so "ship P0a before starting P0b" is enforceable
— P0 as one bucket is the accordion-phase trap** (a single foundation bucket
silently absorbs scope and never ships). Each sub-floor carries its own estimate.

#### P0a — Multi-customer safety floor *(~4–6 weeks)*
Below this floor a second customer is unsafe.
- **Authentication & authorization**: OIDC/SSO (Google / Okta / Azure AD /
  generic) with three-role operator RBAC (viewer / operator / admin) from group
  claims. Replaces the `X-Sentinel-Operator` stub. The alert webhook keeps its
  shared bearer token (ADR 0008).
- **Enforced multi-tenancy**: `tenant_id` enforced at the database via **row-level
  security** (FORCE + fail-closed). Under SHIC (ADR 0015) the tenant is a
  **per-deployment config value** (`SENTINEL_TENANT_ID`), not a per-request
  user→tenant lookup; there is no per-tenant credential vault to build (it
  dissolves under SHIC).

**Progress:** OIDC auth + RBAC, RLS multi-tenancy (ADR 0017; migration 0006),
and the CLI login and `doctor` flows are implemented. Local Postgres and
Keycloak tests exercise isolation, login, refresh, authorization and logout;
the local API test uses a test runtime rather than a live cluster. P0a remains
open pending real-provider compatibility, deployed database-role and tenant
verification, and confirmation of the GitHub RLS CI step. See the
[P0a verification list](../README.md#p0a-verification-still-open) for details.

#### P0b — Operational floor *(~4–6 weeks)*
Below this floor we cannot operate it as a service.
- **In-cluster HA deployment + Helm** for Sentinel itself (stateless or
  leader-elected, multi-instance; no operator laptop in the path).
- **Product self-observability**: SLOs on the agent system itself, alerting on
  its own failures, **LangSmith active in production**.
- **LLM cost & rate governance**: per-tenant budgets, rate limiting, model
  selection, caching.

#### P0c — Compliance-adjacent floor *(~4–8 weeks)*
Below this floor an enterprise buyer's security review fails.
- **Credential security posture**: per-customer least-privilege cluster access,
  secrets management at scale.
- **Immutable audit trail**: extend the event log to a tamper-evident record of
  every action.
- **CD with promotion gates** and a **documented, tested DR** plan.

### P1 — Trust & Safety depth *(before broadening what it touches)*
Harden *how* it acts before widening *what* it acts on.
- **Critic agent** (portfolio Phase 3): automatic draft → critique → revise of
  the hypothesis + remediation before a human sees it.
- **Evaluation harness + golden-scenario regression** (portfolio Phase 6 eval):
  per-capability scores that gate releases — principle #5 made real.
- **Close the two §9 items**: a live Alertmanager rule firing into the webhook;
  a live Slack approval notification.

### P2 — Evidence depth *(app-runtime coverage)*
- **Monitoring / Logging / Correlation / RCA agents** via the Grafana MCP
  (portfolio Phase 2). Closes the honest gap: application-runtime failures (a pod
  Running but degraded) that pod-state alone cannot see.

### P3 — Action breadth *(act where safe, across more classes)*
- **GitOps / GitHub agent + Terraform MCP** (portfolio Phase 5): config/IaC
  remediation via pull request (act, human merges).
- **Database agent** (portfolio Phase 6): investigate + remediate DB-level.
- **AWS MCP / infra investigation** (portfolio Phase 8 pieces): CloudWatch/IAM,
  infra changes still via IaC.

### P4 — Memory *(learn over time, done right)*
- **Memory agent + Postgres MCP + pgvector RAG** (portfolio Phase 4): episodic +
  semantic memory, retrieval of similar past incidents. Replaces the interim
  keyed table that was removed.

### P5 — Operator experience
- **Live operator dashboard** (portfolio Phase 7): incident timeline, agent
  trace viewer, and the approval interface — superseding the Slack-only flow.

### P6 — Scale & GA hardening
- Load/soak testing, event-broker upgrade *if* Postgres-outbox throughput
  demands it, multi-cluster, cost/latency dashboards, penetration testing, and
  compliance groundwork (e.g. SOC 2) for enterprise buyers.

## Definition of launch-ready (the GA gate)

A customer can be onboarded when **all** hold:
- Real auth + enforced tenant isolation + per-customer least-privilege creds.
- Sentinel runs HA in/near the customer boundary; no operator laptop in the path.
- Every action is audited and reversible; verification never false-closes.
- The Critic + regression evals gate every remediation capability.
- Cost/rate controls and self-observability (SLOs + alerting) are in place.
- DR tested; a documented operations runbook exists.

## Note on the architecture doc

The master `Project_Sentinel_Architecture.docx` still carries the **portfolio**
sequencing. This document re-sequences it for the product; the delta is recorded
in `docs/architecture-doc-deltas.md` for folding into the next regeneration.
