# Project Sentinel — instructions for Claude Code

This file is loaded automatically at the start of every Claude Code session
in this repo. Keep it short and current. It exists to give Claude Code the
minimum context to be immediately productive; deep design detail lives in
the architecture doc and ADRs (linked below), not here.

## What this project is

Autonomous platform-engineering agent that investigates operational
incidents on Online Boutique (running on AWS EKS), determines root cause,
proposes remediation, gets human approval, executes it, verifies recovery,
generates the RCA, and builds operational memory over time.

**Design reference (read these first when context is missing):**
- `docs/Project_Sentinel_Architecture.docx` — full architecture, agent
  roster, MCP integration map, phased roadmap.
- `docs/adr/` — every significant decision. Read the index before making
  a decision that might contradict one.

## Current phase

**Phase 1 — Walking skeleton: core done and proven live, then advanced.**
The full Supervisor → Planner → Kubernetes → Risk & Approval → Automation →
Verification → RCA chain runs live on real EKS via the Kubernetes MCP servers,
with the event catalog in Postgres and human approval interrupt/resume. During
live fault testing the remediation was advanced well past the skeleton
(ADRs 0011–0013): the risk node **diagnoses and applies the appropriate fix or
recommends a human one**, a **capped 3-attempt loop**, `escalated`/`resolved`
outcomes, honest verification, resilience. Running provider is **OpenAI**
(ADR 0010, accepted) and write RBAC is **SRE-scoped** (ADR 0013, accepted).

**Two §9 acceptance items remain** to close Phase 1 to the letter: a live
Alertmanager rule firing into the webhook, and a live Slack approval
notification (both currently synthetic/unexercised). **Deferred to their
phases:** operational memory (Phase 4 — Memory agent + Postgres MCP + pgvector
RAG; the interim table was removed), Monitoring/Logging for application-runtime
failures (Phase 2). See `docs/phase-1/design.md` (updated to match the build).

**Now: P0a — product foundation** (this is a real product, not a demo; see
`docs/NORTH_STAR.md` + `docs/product-roadmap.md`, ADR 0014). Deployment is
**SHIC** — one deployment = one tenant (ADR 0015), segment mid-market (ADR
0016). Landed: **enforced multi-tenancy** via Postgres RLS (FORCE + fail-closed,
migration 0006) through the `tenant_scoped` helper, and **real OIDC bearer auth
+ viewer/operator/admin RBAC** (ADR 0017), replacing the `X-Sentinel-Operator`
stub. In progress: the CLI login flow (`sentinel login`) + `doctor` — until it
lands, the CLI and the e2e driver still send the old header and get 401.

## Repo layout

```
agents/     Python agent code + tests.
infra/aws/  Terraform for EKS, VPC, networking. AWS-native provisioning.
k8s/        Kubernetes manifests: namespaces, NetworkPolicies, Chaos Mesh,
            Online Boutique deployment notes.
docs/       Architecture doc, diagram, ADRs.
.github/    CI workflows.
```

## Quality gate (non-negotiable, matches CI)

Before every commit that touches code, these must pass:

**Python (`agents/`):**
```bash
cd agents
ruff check .
ruff format --check .
mypy phase0_raw_tool_calling phase0_first_langgraph_agent sentinel
pytest    # offline tier; the default marker filter excludes integration/rls/e2e/eval
```

A bare `pytest` runs the **offline tier only** because `pyproject.toml`'s
`addopts` applies `-m 'not integration and not e2e and not eval and not rls'` by default.
The other tiers are opt-in: `pytest -m integration` (real Postgres via
testcontainers, needs Docker), `pytest -m rls` (real Postgres via
testcontainers, needs Docker; proves tenant isolation at the database
per ADR 0017), `pytest -m e2e` (live EKS + LLM, costs money),
`pytest -m eval` (LLM quality eval). The offline, integration, and rls tiers run in CI.

**Terraform (`infra/aws/`):**
```bash
cd infra/aws
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
```

Pre-commit is configured (`.pre-commit-config.yaml`) — running
`pre-commit install` once wires the same checks into `git commit` locally.

Never disable a check to make a commit pass. If it fails, fix the code, or
if the check itself is wrong, raise it in chat and we'll change it
consciously via an ADR.

## Conventions this project has committed to

- **Orchestration: LangGraph.** One state graph is the source of truth for
  control flow. No layering the OpenAI Agents SDK on top. (ADR 0001.)
- **Model: config-selectable LLM provider** (Anthropic or OpenAI) via
  `SENTINEL_LLM_PROVIDER`, constructed in `sentinel/llm.py`. Nodes depend only
  on a generic `BaseChatModel`; provider SDKs are imported only in that factory
  — nowhere else outside the raw Phase 0 exercise. (ADR 0001, ADR 0010.)
- **MCP-first integrations.** Every external system (Kubernetes, GitHub,
  Postgres, Grafana stack, Terraform, AWS, Slack) is accessed through an
  MCP server, not a hand-rolled SDK wrapper. Hand-rolled integration is
  the fallback only when no MCP server exists.
- **Read-only by default; approval before any write.** No agent takes a
  side-effectful action against Kubernetes, GitHub, or the database
  without the Risk & Approval agent's approval flow.
- **Events are immutable, versioned, idempotent, correlation-ID-tagged.**
  See §7 of the architecture doc for the catalog.
- **Postgres is the system of record.** AI memory is separate from
  operational state.
- **Every persisted row gets `tenant_id` from Phase 1 onward.** Under SHIC
  (ADR 0015) each deployment is single-tenant; the tenant identity comes
  from `SENTINEL_TENANT_ID` set by Helm values. Isolation is enforced at
  the database by RLS + FORCE RLS (ADR 0017) so that even a query bug
  cannot leak cross-tenant data. If SAIC (SaaS) is ever added as a second
  product, only the tenant-resolution wiring changes — the schema is
  already ready.

## Working style

- Prefer small, focused commits. One logical change per commit.
- New significant decisions get a new ADR under `docs/adr/`. Never edit an
  accepted ADR; supersede it with a new one instead.
- When something needs to change in the architecture doc or the roadmap,
  raise it in chat rather than editing the `.docx` directly from Claude
  Code — the doc is generated from a build script, not hand-edited.
- Tests before the code they test whenever practical. The Phase 0 tests
  are already offline-friendly (fully mocked, no API key needed) — keep
  new tests that way where possible so CI stays fast and free.
- If a task involves multiple files or crosses phase boundaries, propose
  the plan in the terminal before touching anything.

## What NOT to do

- Do not add a second LLM framework alongside LangGraph.
- Do not weaken security defaults (public API endpoint, single NAT,
  `0.0.0.0/0` allowlists, disabling Pod Security Admission) even
  temporarily — the current defaults are the honest ones.
- Do not commit anything under `terraform.tfvars` (real CIDRs, real
  account IDs). The example file is what's tracked.
- Do not `terraform apply` from Claude Code without an explicit,
  in-conversation request. `plan` is fine; `apply` costs money and
  changes real infrastructure.
