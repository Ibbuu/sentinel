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
