# Phase 1 — Walking Skeleton Design

**Status:** Implemented. The walking-skeleton chain is built and proven live;
the remediation behavior was then **advanced well past the original skeleton**
during live fault testing (see ADRs 0011–0013). This document has been updated
to describe the system **as built**, with those advancements folded in.
**Scope owner:** ADRs 0001, 0003, 0004, 0005, 0006, 0008, 0009 landed; the
Phase-1 build then produced ADRs 0010 (config-selectable LLM provider),
0011 (agent grounding), 0012 (production hardening from fault testing),
0013 (intelligent remediation); the product pivot + P0a (product foundation)
added 0014 (pivot + North Star), 0015 (SHIC deployment), 0016 (mid-market
segment), 0017 (auth + tenancy).
**Estimated duration:** 3 weeks (10-15 hrs/week) or 8-10 working days full-time.

> **What changed from the original contract (read before trusting old memory of
> this doc):** the risk node no longer reflexively proposes "delete the pod" —
> it **diagnoses the root cause and either applies the appropriate fix (any write
> tool) or recommends a human fix**; the graph **loops up to 3 approved
> remediation attempts** before escalating; terminal statuses are now
> `closed` / `escalated` / `failed_awaiting_human` / `failed`; every RCA carries
> a recommendation + prevention. The default LLM provider is **OpenAI** (Claude
> billing was blocked; ADR 0010) and the write RBAC is **broadened to SRE scope**
> (ADR 0013) — both accepted decisions. **Operational memory is NOT in Phase 1**
> (it is Phase 4: Memory agent + Postgres MCP + pgvector RAG).
>
> **P0a (product foundation) additions, landed on top of the Phase-1 build:**
> enforced multi-tenancy via Postgres **row-level security** (FORCE + fail-closed,
> migration 0006) bound through the `tenant_scoped` helper; and **real OIDC bearer
> authentication with viewer/operator/admin RBAC** (ADR 0017), replacing the
> `X-Sentinel-Operator` header stub. See §7 (auth) and §6.2/§8 (RLS + its tier).

This document is the implementation contract for Phase 1. Sections 3 through 7
describe the authoritative node contracts as built.

Related reading before starting:

- `CLAUDE.md` — repo conventions, quality bar, do-not-do list
- `docs/adr/0001-langgraph-and-claude.md` — orchestration & model choice
- `docs/adr/0003-kubernetes-mcp-server.md` — read-only + write-scoped MCP
- `docs/adr/0004-incident-data-model.md` — Postgres schemas
- `docs/adr/0005-incident-tooling-integration-strategy.md` — ingesters &
  egress adapters
- `docs/adr/0006-approval-interrupt-mechanics.md` — FastAPI + LangGraph
  in-process, CLI contract

---

## 1. Scope

### What Phase 1 ships

- A real, running FastAPI server that hosts the LangGraph runtime.
- A seven-node LangGraph state graph: Supervisor → Planner → Kubernetes →
  Risk & Approval (with human interrupt) → Automation → Verification →
  RCA & Memory sink.
- Two Postgres-backed things: the operational state schema from ADR 0004
  (as a real migration) and the outbox event log (same table).
- One ingester: an Alertmanager webhook receiver.
- One egress adapter: Slack for approval notifications.
- One MCP integration: the Kubernetes MCP server, deployed twice
  (`k8s-mcp-readonly` and `k8s-mcp-write`) per ADR 0003.
- A `sentinel` CLI with the six commands from ADR 0006 §3.
- The end-to-end scenarios in section 9 run, live, against the real EKS
  cluster from Phase 0.
- **(Advanced, ADRs 0012–0013)** Intelligent remediation: the risk node
  diagnoses root cause and chooses the appropriate fix from the full write
  toolset (delete / scale / SSA-patch a manifest / create a resource) or
  recommends a human fix; a **capped 3-attempt remediation loop**;
  `escalated` / `resolved` outcomes; grounded verification (service-scoped,
  stable-passes); resilience (terminal-error handling, orphan reconciliation,
  LLM retries). These exceed the original skeleton but are proven live and
  gate-green.

### What Phase 1 does NOT ship (deliberately)

These are named so nobody re-invents them mid-phase:

- No Correlation, RCA-ranking, Memory, Documentation, Critic, Evaluation,
  GitHub, Database, or Monitoring/Logging agents. Just the seven from the
  chain above.
- No `pgvector`, no RAG, no semantic memory. RCA text is written to the
  events log and to S3; that's it.
- No PagerDuty, Opsgenie, Jira, ServiceNow, Statuspage, Grafana alerting,
  or Datadog. That's Phase 5.5.
- No dashboard. CLI only. Phase 7 is Phase 7.
- No real auth *in the original Phase 1* — the `X-Sentinel-Operator` header was
  a stub (ADR 0006 §4). **Superseded in P0a:** operator auth is now real OIDC
  bearer tokens with viewer/operator/admin RBAC (ADR 0017); see §7.
- No LangSmith tracing wired to a real project (LangSmith is enabled from
  Phase 0 by env vars — no new work here, just don't remove it).
- No Terraform for Postgres/Redis yet. Postgres runs on RDS provisioned
  in a small extension to `infra/aws/` (see section 6). Redis is deferred
  to Phase 4 when memory needs it.

### Explicit non-goals

- **Multi-instance API server.** Single-process, single-instance. The
  graph runtime and API are the same Python process (ADR 0006 §2).
  Coordinating multiple instances is a Phase 8 concern.
- **Real-time push to the CLI.** CLI polls (ADR 0006 §4). Slack push
  covers the "please notify me" case.
- **Perfection.** This is a walking skeleton. One incident type, one
  fault, one remediation, one happy path, one rejection path. Depth
  comes in later phases.

---

## 2. Module layout

Target directory structure at the end of Phase 1. Every file has a
one-line purpose comment; anything more elaborate belongs in the code.

```
agents/
  sentinel/                    NEW top-level package for Phase 1 code
    __init__.py
    config.py                  env-var config (settings via pydantic-settings)
    tenancy.py                 deployment tenant id (SHIC — ADR 0015), scoped
                               by RLS at the DB in P0a (ADR 0017); helper for callers
    db/
      __init__.py
      engine.py                sqlalchemy async engine + session factory
      models.py                sqlalchemy ORM models mirroring ADR 0004
      migrations/
        env.py                 alembic env
        versions/
          0001_phase1_core.sql see section 6
    events/
      __init__.py
      envelope.py              Event dataclass (§7 of architecture doc envelope)
      catalog.py               concrete event types + payloads
      outbox.py                write-in-transaction helper (ADR 0004 outbox)
      relay.py                 background async task, SELECT ... FOR UPDATE SKIP LOCKED
    ingesters/
      __init__.py
      base.py                  Ingester Protocol (ADR 0005 §Ingestion abstraction)
      alertmanager.py          Phase 1 ingester
      manual.py                Phase 1 ingester (backs POST /incidents)
    egress/
      __init__.py
      base.py                  EgressAdapter Protocol (ADR 0005 §Egress abstraction)
      slack.py                 Phase 1 egress adapter
    graph/
      __init__.py
      state.py                 IncidentState TypedDict
      nodes/
        supervisor.py
        planner.py
        kubernetes.py          uses k8s-mcp-readonly for investigation
        risk.py                calls interrupt() (ADR 0006 §1)
        automation.py          uses k8s-mcp-write, only after approval
        verification.py
      builder.py               assembles the StateGraph, compiles with checkpointer
    mcp/
      __init__.py
      kubernetes.py            client for the two K8s MCP servers (ADR 0003)
    api/
      __init__.py
      app.py                   FastAPI application factory
      routes/
        alerts.py              POST /alerts/alertmanager
        incidents.py           per ADR 0006 §API contract
        approvals.py           per ADR 0006 §API contract
      startup.py               resume-interrupted-threads routine (ADR 0006)
    cli/
      __init__.py
      main.py                  Click/Typer entry point: `sentinel`
      commands/
        approvals.py           pending / show / decide
        incidents.py           list / show / report / attach
    tests/
      unit/                    per-module unit tests (mocked)
      integration/             with real Postgres (via testcontainers)
      e2e/                     against a running EKS cluster (opt-in, tagged)
  # Phase 0 code stays in place unchanged:
  phase0_raw_tool_calling/
  phase0_first_langgraph_agent/
  conftest.py
  pyproject.toml
  requirements.txt
```

Two structural rules Claude Code should preserve:

- **No cross-cutting imports between agents.** A node in `graph/nodes/`
  imports from `db/`, `events/`, `mcp/` — never from another node module.
  This keeps agent contracts tight.
- **Every DB access goes through `db/models.py` + a repository function.**
  Raw SQL is only in the migration file. This is what makes the future
  RLS enforcement of `tenant_id` (post-Phase 7) a repository-layer change,
  not a codebase-wide rewrite.

---

## 3. The LangGraph state graph

### 3.1 State schema

```python
class IncidentState(TypedDict):
    tenant_id: UUID
    incident_id: UUID
    correlation_id: UUID

    # Populated by the trigger (Alertmanager or manual)
    trigger: TriggerRef      # {"kind": "alert" | "manual", "payload": {...}}

    # Populated by nodes as they run
    plan: Plan | None
    evidence: list[EvidenceRef]
    hypothesis: Hypothesis | None
    proposed_action: ProposedAction | None
    approval: ApprovalDecision | None
    remediation_result: RemediationResult | None
    verification_result: VerificationResult | None

    # Advanced remediation (ADR 0013)
    recommendation: str | None          # always set once risk has run
    remediation_attempts: int           # capped-loop counter (≤3)
    resolved: bool                      # service already healthy → close, don't escalate

    # Metadata
    messages: Annotated[list[AnyMessage], add_messages]  # LLM history
```

**Note on typing.** All the referenced types (`TriggerRef`, `Plan`,
`EvidenceRef`, etc.) live in `graph/state.py` as pydantic models. They
carry pointers (`incident_id`, `plan_id`, `evidence_ids: list[UUID]`),
not blobs — the actual data lives in Postgres. State stays lean; DB is
the source of truth.

### 3.2 Nodes and edges

```
        START
          │
          ▼
     supervisor ◄──────────────┐
          │                    │
          ▼                    │
       planner                 │
          │                    │
          ▼                    │
      kubernetes ──────────────┘  (loop: re-investigate before the next attempt)
          │  ▲
          ▼  │ route_after_supervisor: "proceed" once evidence exists
     supervisor
          │
          ▼
        risk          ── interrupt() ──► [operator via CLI/API]
          │  (recommend-only: no action to approve → straight to RCA sink)
          │◄──────── Command(resume=...) ───────┘
          │
     ┌────┴─────────┐
     ▼              ▼
 automation      rca_sink        (rejected → failed_awaiting_human;
     │                            recommend-only → escalated)
     ▼
verification
     │  route_after_verification
     ├──── recovered ──────────► rca_sink → END   (status=closed)
     └──── not recovered & attempts < 3 ──► kubernetes  (try a different fix)
                     attempts == 3 ───────► rca_sink → END   (status=escalated)
```

**Supervisor is visited on every investigation pass.** First it routes the
trigger to the planner; once evidence exists it returns `"proceed"` toward the
risk node. On a remediation-loop iteration the graph re-enters `kubernetes`
(re-investigate) → `supervisor` → `risk`, so each retry reasons over fresh
state. The capped loop (≤3 attempts, ADR 0013) is the honest generalization of
the old "gather more evidence" stub.

**The RCA sink** (the `documentation` node in Phase 4+) writes a plain-text RCA
— root cause, what was done, outcome, **recommendation, and prevention** — to
the events log and S3, and sets the terminal status: `closed` (verified fix or
already-healthy), `escalated` (diagnosed + recommendation, not auto-fixable or
attempts exhausted), `failed_awaiting_human` (operator rejected), or `failed`
(a node error). It emits `RCAGenerated`, `IncidentClosed`, `MemoryUpdated`. The
full Documentation + Memory agents are Phase 4.

### 3.3 Checkpointer

`AsyncPostgresSaver` from `langgraph.checkpoint.postgres.aio`. Connection
string comes from the same DATABASE_URL as the ORM. Thread ID format:
`{tenant_id}:{incident_id}` (ADR 0004).

---

## 4. Node contracts

Each node section states: **input**, **output**, **side effects**, **MCP
tools used** (if any), **invariants**. Nodes must respect these; anything
outside is a design change and belongs in a new ADR.

### 4.1 Supervisor

- **Input:** `IncidentState`.
- **Output:** unchanged state; routes to next node via return.
- **Side effects:** emits `PlanGenerated` on first visit if it decided to
  produce a plan (in Phase 1 this always happens — the planner is
  always the next node). No DB writes here beyond the event.
- **MCP tools:** none.
- **Invariants:**
  - Never calls the LLM in Phase 1 (routing is deterministic).
    Phase 2 changes this.
  - Never proposes remediations. That's the risk node.

### 4.2 Planner

- **Input:** `IncidentState` with `trigger`.
- **Output:** `IncidentState` with `plan` set.
- **Side effects:** creates a row in `plans`; emits `PlanGenerated` (the
  supervisor already logged the intent — this is the concrete plan).
- **MCP tools:** none. Uses the LLM directly for planning.
- **Invariants:**
  - Plan is always at most 3 steps in Phase 1. LLM prompt enforces this.
  - Every step names one MCP tool the Kubernetes agent will call. Vague
    steps ("look around") are rejected in a validation pass; the node
    re-prompts once, then errors.

### 4.3 Kubernetes

- **Input:** `IncidentState` with `plan`.
- **Output:** `IncidentState` with `evidence` populated.
- **Side effects:** writes one `evidence` row per tool call; emits
  `EvidenceCollected` per row.
- **MCP tools:** **`k8s-mcp-readonly` only.** Never `k8s-mcp-write`.
  This is the strong version of the read-only-by-default principle —
  the write server isn't even in this node's tool set.
- **Invariants:**
  - Every tool call and its result is persisted before returning (via an
    `_EvidenceRecorder` callback, so failed calls are recorded too).
  - The multi-tool autonomous sub-loop runs on LangGraph's
    `create_react_agent` (ADR 0001 amendment), not the Claude Agent SDK —
    this keeps the node provider-agnostic (ADR 0010). The supervisor still
    only sees one node finish.
  - **Deep, failure-aware diagnosis (ADR 0013):** it lists the namespace to
    resolve the alert's short service name to the exact failing pod's FULL
    name, then gathers the waiting/terminated reason, exit code, restart
    count, events, current+previous logs, resource limits, **and the owning
    Deployment manifest** (so a spec-level fix is constructable). If a pod is
    Running but its logs show a dependency error, it investigates that
    dependency too.

### 4.4 Risk (with human interrupt)

- **Input:** `IncidentState` with `evidence`.
- **Output:** `IncidentState` with `hypothesis`, `recommendation`, and
  (when the agent proposes an action) `proposed_action` + `approval`; or
  `resolved=True` when the service is already healthy.
- **What it does (ADR 0013):** it reasons like an SRE — **diagnose** the root
  cause, then decide:
  - `remediable=True` → propose the single best next action from the **real
    write toolset** (`pods_delete`, `resources_scale`,
    `resources_create_or_update` for spec fixes, `resources_delete`, …) with
    structured verification, and request approval (below).
  - `remediable=False` → no action; the `recommendation` is the deliverable
    and the incident routes to the sink as **`escalated`**.
  - `already_resolved=True` (the service is healthy — a transient alarm) →
    no action, routes to the sink as **`closed` (resolved)**. It never takes
    a destructive action on a healthy pod.
  - `recommendation` is **always** produced.
- **Side effects (remediable path, before interrupt, one transaction):**
  writes one `hypotheses` row; writes one pending `approvals` row (full
  proposed action incl. the recommendation, reason, expected impact, risk
  score, rollback plan, structured verification checks); emits
  `HypothesisGenerated` + `ApprovalRequested`; calls `interrupt()` with
  `{"approval_id": ..., "summary": ...}`.
- **Side effects (recommend-only / resolved path):** writes the `hypotheses`
  row + emits `HypothesisGenerated`, then returns **without** an approval or
  interrupt.
- **Side effects (after resume, one transaction):** updates the `approvals`
  row with the decision, emits `ApprovalGranted` / `ApprovalRejected`.
- **Loop re-entry (ADR 0013):** on a retry the node re-assesses over fresh
  evidence and is told which prior remediations failed, so it proposes a
  *different* action or escalates.
- **MCP tools:** none. Reasoning-only node (it names tools; automation calls
  them).
- **Invariants:**
  - The `approvals` row is persisted before `interrupt()` — the API reads it
    by `approval_id`, not from the interrupt payload.
  - **Grounding (ADRs 0011–0013):** the proposed target must appear in the
    tool **outputs** (not the echoed inputs); `action_type` and every
    verification tool must be a **real** MCP tool; unparseable/ungrounded
    output re-prompts up to 3 times, then errors. The `resource` manifest for
    an SSA patch is deliberately exempt from target-grounding (it is
    intentionally modified) — guarded by tool grounding + human approval.
  - Verification checks are structured JSON per ADR 0004 §Amendment.
  - Every write still requires human approval (Phase 1 rule; auto-approval is
    Phase 8).
  - **Operational memory is NOT consulted here** — that is Phase 4.

### 4.5 Automation

- **Input:** `IncidentState` with `approval.decision == "approved"`.
- **Output:** `IncidentState` with `remediation_result` set and
  `remediation_attempts` incremented.
- **Side effects:**
  - Writes one `remediations` row.
  - Emits `RemediationExecuted` with the tool call's output.
- **MCP tools:** **`k8s-mcp-write` only.** RBAC (ADR 0003, broadened in
  ADR 0013) is scoped to the `online-boutique` namespace but now covers the
  resources an SRE remediates (services, configmaps, PVCs, resourcequotas,
  networkpolicies, HPAs, PDBs, …) — never nodes or cluster-scoped resources.
- **Invariants:**
  - Called only when the graph resumed with `approved`.
  - It looks up the write tool named by `proposed_action.action_type` and
    invokes it with `action_input`; an unknown tool or a raised error is a
    recorded `failed` remediation, not a crash. `resources_create_or_update`
    wants the manifest as a *string*, so a JSON object is serialized
    defensively (ADR 0013).
  - One action per invocation, but the graph may loop up to **3 approved
    attempts** (each separately approved) so an incident that needs a
    sequence — or an alternative after a failure — is handled (ADR 0013).

### 4.6 Verification

- **Input:** `IncidentState` with `remediation_result`.
- **Output:** `IncidentState` with `verification_result` set.
- **Side effects:** writes one `verifications` row; emits
  `VerificationSucceeded` or `VerificationFailed`.
- **MCP tools:** `k8s-mcp-readonly`.
- **Invariants:**
  - Checks are declared as structured JSON in the approval's
    `verification` field (from the risk node), per ADR 0004 §Amendment. The
    node calls each named tool and evaluates each assertion — no LLM
    interpretation between "what was promised" and "what was checked".
  - **Honest recovery, not a false pass (ADR 0012):** the check must be
    scoped to the specific service (`labelSelector: app=<svc>`), and it must
    pass on **several consecutive polls** — a CrashLoopBackOff pod is briefly
    "Running" between crashes, so a single/first-pass check would falsely
    succeed. MCP content-block output is flattened to text so `contains`
    assertions work.
  - Failed MCP calls become failed checks, not exceptions (partial
    verification beats an aborted run).

### 4.7 RCA sink

- **Input:** `IncidentState` fully populated.
- **Output:** `IncidentState` unchanged; sets `incidents.status`.
- **Final status (ADR 0013):** `failed_awaiting_human` (operator rejected);
  `escalated` (no approval — recommend-only, or attempts exhausted); `closed`
  (verified fix, or `resolved` = already healthy); otherwise `failed`.
- **Side effects:**
  - Writes a plain-text RCA — root cause, actions, outcome, **Recommended
    remediation, and Prevention** — to `events` and to
    `s3://<bucket>/rca/{tenant_id}/{incident_id}.md`. The recommendation is
    appended verbatim so it never depends on the narrator.
  - Emits `RCAGenerated`, `IncidentClosed`, `MemoryUpdated` (the last is a
    stub in Phase 1 — the real Memory agent is Phase 4).
- **MCP tools:** none. LLM produces the plain-text RCA.
- **Invariants:**
  - Never fails the incident. If the LLM errors, it writes a placeholder and
    still closes; if S3 is down, it logs and still closes.

---

## 5. Event flow

Every event from the flow below is written to the `events` table in the
same transaction as its underlying state change (ADR 0004 outbox
pattern). The relay task publishes to subscribed egress adapters and
in-process subscribers.

**Alert-triggered happy path:**

```
AlertReceived            (alertmanager ingester)
IncidentCreated          (supervisor entry)
PlanGenerated            (planner)
EvidenceCollected × N    (kubernetes)
HypothesisGenerated      (risk)
ApprovalRequested        (risk, at interrupt)
[ external: Slack push via egress adapter ]
[ external: operator sees `sentinel approvals pending` ]
ApprovalGranted          (risk, on resume)
RemediationExecuted      (automation)
VerificationSucceeded    (verification)
RCAGenerated             (sink)
IncidentClosed           (sink)
MemoryUpdated            (sink, stub in Phase 1)
```

**Manual-triggered happy path** — same as above but starts with
`IncidentReportedManually` instead of `AlertReceived`. `IncidentCreated`
and everything downstream is identical, because agents subscribe to
`IncidentCreated`, not the trigger events (ADR 0004 §Event catalog
additions).

**Rejection path:** `ApprovalRequested → ApprovalRejected → RCAGenerated
→ IncidentClosed(status=failed_awaiting_human) → MemoryUpdated`.

**Recommend-only / escalation path (ADR 0013):** when the agent cannot safely
auto-fix, no `ApprovalRequested` is emitted; the flow is
`HypothesisGenerated → RCAGenerated → IncidentClosed(status=escalated) →
MemoryUpdated`, and the RCA carries the recommendation.

**Retry loop (ADR 0013):** on `VerificationFailed` with attempts remaining, the
graph re-investigates and the risk node proposes a different remediation —
another `EvidenceCollected × N → HypothesisGenerated → ApprovalRequested →
… → RemediationExecuted → Verification…` cycle, up to 3 attempts, then
`IncidentClosed(status=escalated)`. (The original single-shot
`VerificationFailed → status=failed` behavior was replaced by this loop.)

**Already-healthy path:** a transient alarm on a healthy service resolves with
no action: `HypothesisGenerated → RCAGenerated → IncidentClosed(status=closed)
→ MemoryUpdated`.

---

## 6. Postgres

### 6.1 Provisioning

Extend `infra/aws/` with a small module for RDS (`infra/aws/rds.tf`):

- Single-AZ `db.t4g.small` running Postgres 16, in the private subnets
  from Phase 0.
- Security group allows inbound 5432 only from the EKS node security
  group.
- Storage: 20 GB gp3, encrypted with the same KMS key used for K8s
  secrets encryption.
- Automated backups: 7-day retention (production default).
- Deletion protection: enabled (production default).
- No public accessibility.
- **Password: AWS-managed master password with automatic rotation
  (ADR 0009)** — never in Terraform state. Two Secrets Manager entries: the
  managed `master_user_secret` (password) and a connection-metadata secret;
  the operator builds `DATABASE_URL` from both. **ExternalSecrets was
  deferred** — the Phase-1 local API process reads the secret directly; a
  cluster consumer (ExternalSecrets) revisits when the app runs in-cluster
  (Phase 5.5/7).

> **Demo overrides (gitignored `terraform.tfvars`):** the acceptance runs
> used AWS-Free-Plan-eligible sizes (`db.t4g.micro`), backup retention 0, and
> `deletion_protection=false` / `skip_final_snapshot=true` for one-step
> teardown. The repo defaults above are the honest production values; both are
> variables (`db_instance_class`, `db_backup_retention_period`,
> `db_deletion_protection`, `db_skip_final_snapshot`).

Multi-AZ, Postgres parameter tuning, read replicas — Phase 8 hardening.

### 6.2 Migrations

Applied via Alembic; each is a `.py` that executes a sibling `.sql`
statement-by-statement. Phase-1 landed four migrations (each gap from ADR
0004 became a new ADR + migration, as intended); a fifth is the first
P0a migration, called out here so the migration story reads
end-to-end even though it's not Phase-1 scope:

- `0001_phase1_core` — the ADR 0004 schema (as amended for manual incidents).
- `0002_event_deliveries` — per-subscriber outbox delivery tracking.
- `0003_verification_jsonb` — `approvals.verification` as JSONB.
- `0004_dedup_and_resumeable` — ingestion dedup fingerprint +
  `approvals.resumeable`.
- `0006_rls` — **P0a** row-level security: ENABLE + **FORCE** ROW LEVEL
  SECURITY + `tenant_isolation` policy (USING **and** WITH CHECK) on every
  tenant-scoped table; fail-closed `app.tenant_id` (ADR 0017 §5). Not
  Phase-1; the first P0a migration.

`0006` is head. (An interim `0005_incident_memory` was built and then removed:
operational memory belongs to Phase 4, done the architecture's way — a Memory
agent through a Postgres MCP server with pgvector RAG — not a hand-rolled table.)

### 6.3 Data seeding

One tenants row on migration:

```sql
INSERT INTO tenants (id, name)
VALUES ('00000000-0000-0000-0000-000000000001'::UUID, 'default')
ON CONFLICT DO NOTHING;
```

That UUID is the value of `SENTINEL_TENANT_ID` in `config.py`. Under SHIC
(ADR 0015) each deployment ships with its own tenant identity, configured
via Helm values `tenantId` and `tenantName` and exposed to the runtime as
environment variables `SENTINEL_TENANT_ID` (this UUID) and
`SENTINEL_TENANT_NAME` (a human-readable label used in UI/logs). Tenant
resolution is deployment-scoped rather than per-request (ADR 0017 §4).

---

## 7. API endpoints

Route table. Request/response shapes are pydantic models in
`api/routes/*.py`. Operator routes (incidents, approvals) require an **OIDC
bearer token** (ADR 0017): every one needs at least the `viewer` role, and
write routes additionally require `operator`. A valid token with no matching
role is `403`; a missing/invalid token is `401`. The `/alerts/*` machine
webhook authenticates with a shared bearer token instead (ADR 0008); health is
open.

| Method | Path | Purpose | Auth |
|---|---|---|---|
| `POST` | `/alerts/alertmanager` | Alertmanager webhook receiver | webhook token |
| `POST` | `/incidents` | Create a manual incident | operator |
| `POST` | `/incidents/{id}/attachments` | Get presigned S3 URL for upload | operator |
| `GET`  | `/incidents` | List incidents (filterable) | viewer |
| `GET`  | `/incidents/{id}` | Get one, with linked children | viewer |
| `GET`  | `/approvals` | List pending approvals | viewer |
| `GET`  | `/approvals/{id}` | Get one, with incident context | viewer |
| `POST` | `/approvals/{id}/decide` | Record decision, resume graph | operator |
| `GET`  | `/healthz` | Liveness (returns 200 always if the process is up) | open |
| `GET`  | `/readyz` | Readiness (DB + K8s MCP reachable) | open |

`/healthz` and `/readyz` are separate on purpose — Kubernetes needs to
distinguish "process is up" from "process is ready to serve." The
distinction matters during the resume-interrupted-threads startup phase
(section 8): the pod is live but not ready until that scan completes.

---

## 8. Testing strategy

Five tiers. Unit, integration, and rls run in CI on every PR; e2e and
eval are opt-in.

**Unit tests** (`agents/tests/unit/`): every module. Mock every network
call. Runtime under 30s for the whole suite. This is where node
contracts get proved: a fake state → run the node → assert the state
change and the emitted events.

**Integration tests** (`agents/tests/integration/`): tagged
`@pytest.mark.integration`, run with `pytest -m integration`. Real
Postgres via testcontainers (needs Docker). Real ingesters, real
outbox relay, real event dispatch. Mocked LLM
(`FakeMessagesListChatModel` from the Phase 0 tests) and mocked K8s
MCP. Runtime under 3 minutes for the whole suite. This is where "the
graph actually runs end to end with real DB state" gets proved.

**RLS tests** (`agents/tests/rls/`): tagged `@pytest.mark.rls`, run
with `pytest -m rls`. Real Postgres via testcontainers (needs Docker).
Proves tenant isolation at the database — the P0a defense-in-depth
holds regardless of what the app-code does. Two shapes:

The test container's initial Postgres user is a superuser, which bypasses RLS
even with `FORCE`. The RLS fixture creates a non-superuser table owner without
`BYPASSRLS`, runs migrations as that role, and tests the role's attributes and
ownership before relying on the isolation checks. Application database roles
must likewise not be superusers or have `BYPASSRLS`.

- **Structural (per-table).** Enumerates every tenant-scoped table via
  a maintained list; asserts each has RLS ENABLED, FORCE RLS set, and a
  `tenant_isolation` policy present. Adding a tenant-scoped table
  without wiring RLS is a hard failure at collection time, not a missing
  coverage line.
- **Functional (on `incidents`, since every tenant-scoped table shares
  the identical policy shape).** Cross-tenant read isolation (session
  scoped to tenant A cannot see tenant B rows); `WITH CHECK` write
  isolation (cannot INSERT a row for a foreign tenant even when the
  session is scoped correctly); fail-closed on missing `app.tenant_id`
  (any query outside `TenantScopedRepository` errors rather than
  silently returning zero rows). See ADR 0017 §6 for the reasoning
  behind the structural + one-functional pattern rather than
  full-functional-per-table.

**E2E tests** (`agents/tests/e2e/`): tagged `@pytest.mark.e2e`, run
with `pytest -m e2e`. Talks to a real EKS cluster and the configured
LLM provider (ADR 0010, default OpenAI). This is the tier that runs the
acceptance-criteria scenario in section 9. Not run on every PR — it
costs money and needs credentials. Run as a nightly job or manually
before merging a big change.

**Eval tests** (`agents/tests/eval/`): tagged `@pytest.mark.eval`, run
with `pytest -m eval`. Scores LLM output quality on a curated corpus
(hypothesis quality, plan quality, RCA quality). Costs LLM tokens; not
in CI. Foreshadows the regression eval harness (P1) that will gate
every release.

**Startup routine (interrupted-threads resume).** The
`api/startup.py` routine, on FastAPI startup, scans the checkpointer for
threads that were mid-interrupt when the process died. It doesn't resume
them automatically — that would risk executing stale remediations
against a cluster that may have moved on. Instead, it emits a warning
log for each and marks them `resumeable=True` in the approval row. The
CLI shows them in `sentinel approvals pending` with a `[resumeable]`
flag. The operator explicitly decides. This is one of those decisions
that looks over-cautious until the first time a stale approval nearly
executes a wrong action.

---

## 9. Acceptance criteria

**Status: the core chain is proven live, repeatedly. Two acceptance items
below are not yet exercised live** (marked ⧗) — they are the honest remaining
Phase-1 gaps.

The end-to-end flow, run against the real Phase 0 EKS cluster:

1. A real fault is induced (OOMKilled / ImagePullBackOff / CrashLoop /
   scaled-to-zero, or a Chaos Mesh manifest).
2. ⧗ An Alertmanager rule fires and posts to `POST /alerts/alertmanager`.
   **Not yet wired live** — every run to date used a synthetic Alertmanager
   payload posted directly to the webhook (the `-m e2e` suite does this, and
   `k8s/observability/` documents the real rule as a manual step).
3. Supervisor → Planner → Kubernetes investigates via `k8s-mcp-readonly` and
   records evidence rows (pod status/logs/events + the owning Deployment).
4. The Risk agent **diagnoses the root cause** and either proposes the
   appropriate fix (e.g. raise the memory limit for OOM, scale up a
   scaled-to-zero workload, delete a transiently-stuck pod) with a risk
   score, rollback plan, and verification checks, or **recommends** a human
   fix. Calls `interrupt()` when it proposes an action.
5. ⧗ A Slack message posts to `#sentinel-approvals`. **Implemented but not
   exercised live** (no webhook configured).
6. The operator runs `sentinel approvals pending / show <id> / decide <id>
   --approve`.
7. The Automation agent applies the approved action via `k8s-mcp-write`.
8. The Verification agent confirms the **specific service** recovered
   (scoped + stable). If it did not and attempts remain, the graph loops and
   the agent tries a different fix (≤3 attempts).
9. The RCA sink writes an RCA (with recommendation + prevention) to the
   events log and S3, and sets the terminal status.
10. `sentinel incidents show <incident_id>` prints the incident + children.

**Outcomes proven live (the `-m e2e` suite, against real faults):**
- Resolvable fault (OOM) → **`closed`** with a succeeded remediation.
- Un-auto-fixable fault (ImagePull) → **`escalated`** with a recommendation.
- Healthy service (transient alarm) → **`closed` (resolved)**, no action.
- Operator rejects → **`failed_awaiting_human`**, no remediation.
- Manual-report trigger → owned to a terminal state.
- Duplicate alert → deduped into one incident.

**That's Phase 1's core, done and exceeded.** The two ⧗ items (a live
Alertmanager rule; a live Slack notification) are the remaining work to satisfy
§9 to the letter.

---

## 10. Deferred items noticed while writing

Not gaps — items I recognized as real work that shouldn't be
Phase 1's problem. Each gets a home:

- **Idempotency at the alertmanager ingester.** Alertmanager retries
  webhooks. First webhook creates the incident; retries within a window
  should attach to it, not create duplicates. Phase 1 uses a simple
  fingerprint hash + `INSERT ... ON CONFLICT DO NOTHING` on a
  `(tenant_id, fingerprint, opened_within_hour)` unique constraint.
  Enough for Phase 1; smarter deduplication is Phase 5.5.
- **Rate limiting** on all API endpoints. Not shipped in Phase 1;
  becomes a real concern once ingesters are public-facing (Phase 5.5).
- **API versioning.** Endpoints are `/v1/*` from day one, prefixed at
  the router level. Zero cost now, saves a rewrite later.
- **Structured logging.** Python `structlog` from day one, JSON output
  in production, key-value pairs including `tenant_id`, `incident_id`,
  `correlation_id` on every log line. This is table stakes and Claude
  Code should just do it — no ADR needed.
- **Secret rotation** for the RDS password. RDS supports Secrets
  Manager–managed rotation natively; enable it in the Terraform. Small
  addition, real security posture win.
- **Alembic online vs offline migration mode.** For Phase 1, offline
  (SQL-generation) is enough — the migration runs once, at deploy. Real
  zero-downtime online migrations are a Phase 8 concern.

---

## 11. How Phase 1 was built

The build order that was followed (it minimized rework):

1. Extended `infra/aws/` with `rds.tf` and applied it.
2. Wired `config.py`, `db/engine.py`, `db/models.py`; ran the migration.
3. Wrote `events/envelope.py` + `events/catalog.py` + `events/outbox.py`
   with unit tests — small, and it clarified the event vocabulary before the
   nodes started emitting them.
4. Wrote `graph/state.py` — the pydantic models for `IncidentState` fields.
5. Wrote `mcp/kubernetes.py` — the two clients, verified by hand against the
   deployed servers (`k8s-mcp-readonly` and `k8s-mcp-write`).
6. Wrote the seven nodes, node-by-node, with unit tests each: supervisor,
   planner, kubernetes, risk (with interrupt), automation, verification, RCA
   sink.
7. Assembled the StateGraph in `graph/builder.py`.
8. Wrote `api/app.py` + routes + startup routine.
9. Wrote the CLI (`cli/main.py` + commands).
10. Wrote the alertmanager ingester and the Slack egress adapter.
11. Wrote and ran the e2e acceptance tests — then, during live fault testing,
    advanced the remediation well past the walking skeleton (ADRs 0011–0013:
    intelligent diagnose/remediate-or-recommend, capped loop, honest
    verification, resilience).
