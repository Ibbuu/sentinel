# Project Sentinel — Product Roadmap (launch-sequenced)

**Status:** Proposed (product pivot, 2026-08-18) — refine before committing to
dates. See `docs/NORTH_STAR.md` and `docs/adr/0014-product-pivot-and-north-star.md`.

This **re-sequences** the portfolio roadmap in the architecture doc (§11) for a
**sellable, multi-customer product**. The portfolio order pushed auth,
multi-tenancy, security, HA, and the dashboard to the end. For a product those
are **entry requirements**, not finishing touches, so they move to the front.
The portfolio phase numbers still exist; this maps them onto product phases.

## Done

- **Phase 0 — Foundations** and **Phase 1 — Walking skeleton**, advanced well
  past the skeleton: intelligent diagnose → remediate-or-recommend, capped loop,
  honest verification, SRE-scoped RBAC, resilience. Proven live (6/6 e2e),
  CI-green. This is the validated **core value**, not yet a product.

## Product phases (proposed order)

### P0 — Product Foundation *(the gate to any paid customer)*
The things without which we cannot sell or safely run for a second customer.
- **Authentication & authorization**: OIDC/SSO, user management, operator RBAC.
  Replace the `X-Sentinel-Operator` stub and shared webhook token.
- **Multi-tenancy isolation**: enforce `tenant_id` (row-level security), user→
  tenant mapping, and **per-customer cluster credentials** — no shared defaults.
- **Credential & secret security at scale**: per-customer least-privilege
  cluster access, secrets management, complete action audit (extend the event
  log to a tamper-evident audit trail).
- **Real deployment model**: run Sentinel **in-cluster / hosted**, not a local
  process over a port-forward; Helm chart for Sentinel itself; **HA**
  (stateless or leader-elected, multi-instance).
- **LLM cost & rate governance**: per-tenant budgets, rate limiting, model
  selection, caching.
- **Product self-observability**: LangSmith active, SLOs on the agent system
  itself, alerting on its own failures, a CD pipeline, and DR.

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
