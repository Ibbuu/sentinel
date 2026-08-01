# Project Sentinel

Autonomous platform-engineering agent: investigates operational incidents on
a real multi-tier app running on AWS EKS, determines root cause, proposes
remediation, gets human approval, executes it, verifies recovery, writes the
RCA, and builds operational memory over time.

Full design reference: **[`docs/Project_Sentinel_Architecture.docx`](docs/Project_Sentinel_Architecture.docx)**
(agent roster, MCP integration map, phased roadmap). Design decisions are
recorded as ADRs under **[`docs/adr/`](docs/adr/README.md)**.

This project is built across two working surfaces — a chat interface for
design decisions and a terminal-based Claude Code session for
implementation. If you're picking this up fresh, read
**[`docs/working-across-chat-and-claude-code.md`](docs/working-across-chat-and-claude-code.md)**
first, then let Claude Code auto-load `CLAUDE.md` when you start it in the
repo root.

## Repo layout

```
agents/     Python agent code + tests. Phase 0 exercises in place.
infra/aws/  Terraform for the EKS cluster, VPC, and networking.
k8s/        Kubernetes manifests: namespaces + Pod Security Admission,
            NetworkPolicies, Chaos Mesh fault scenarios, Online Boutique
            deployment notes.
docs/       Architecture doc, diagram, and ADRs.
.github/    CI workflows (agents-ci.yml, infra-ci.yml).
```

## Quality bar (runs on every push via GitHub Actions)

**Python (`agents/`):** ruff lint + format check, mypy `--strict`, pytest.
Tests mock every network call — the whole suite runs offline, no API key
needed.

**Terraform (`infra/aws/`):** `terraform fmt -check`, `terraform validate`,
tfsec security scan.

**Local:** `pre-commit install` runs the same checks before every commit.
`.pre-commit-config.yaml` is wired up already; you just need to install the
tool once (`pip install pre-commit`).

## Phase 0 walkthrough

1. **Learning exercise** — `agents/README.md`: raw Anthropic tool-calling
   loop, then the same problem as a two-node LangGraph state graph, then
   turn on LangSmith tracing. This runs offline against mocked cluster
   data; no cloud infra required.
2. **Cloud infra** — `infra/aws/`: `cp terraform.tfvars.example
   terraform.tfvars`, fill in `admin_cidr_blocks`, then
   `terraform init && terraform plan && terraform apply`. Needs your own
   AWS credentials.
3. **Cluster security baseline** — `k8s/security/`: apply after the cluster
   exists. Namespaces with restricted Pod Security Admission,
   default-deny NetworkPolicies with the DNS carve-out that keeps them
   from breaking the cluster.
4. **Sample workload** — `k8s/online-boutique/README.md`: deploy Online
   Boutique. Two options given (Helm or Kustomize).
5. **Fault injection** — `k8s/chaos-mesh/`: install Chaos Mesh, apply the
   Phase 0 scenario.

Do 1 in parallel with 2-5, not after — the Python exercise is mocked on
purpose so it doesn't gate on the cluster existing.

## What Phase 1 changes

The mocked tools in `agents/` are replaced by real calls through the
Kubernetes MCP server against the cluster from step 2, and the single-node
graph becomes the Supervisor → Planner → Kubernetes agent → Risk & Approval
→ Automation → Verification chain. See §11 of the architecture doc.
