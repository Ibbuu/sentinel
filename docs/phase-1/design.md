# Phase 1 — Walking Skeleton Design

**Status:** Ready to implement
**Scope owner:** ADRs 0001, 0003, 0004, 0005, 0006 all landed
**Estimated duration:** 3 weeks (10-15 hrs/week) or 8-10 working days full-time

This document is the implementation contract for Phase 1. It exists to be
followed, not restated: Claude Code should treat sections 3 through 7 as
authoritative and raise anything ambiguous back to chat rather than
inventing a resolution.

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
- A six-node LangGraph state graph: Supervisor → Planner → Kubernetes →
  Risk & Approval (with human interrupt) → Automation → Verification →
  RCA & Memory sink.
- Two Postgres-backed things: the operational state schema from ADR 0004
  (as a real migration) and the outbox event log (same table).
- One ingester: an Alertmanager webhook receiver.
- One egress adapter: Slack for approval notifications.
- One MCP integration: the Kubernetes MCP server, deployed twice
  (`k8s-mcp-readonly` and `k8s-mcp-write`) per ADR 0003.
- A `sentinel` CLI with the six commands from ADR 0006 §3.
- The end-to-end happy path in section 9 runs, live, against the real EKS
  cluster from Phase 0 with the Chaos Mesh fault scenario.

### What Phase 1 does NOT ship (deliberately)

These are named so nobody re-invents them mid-phase:

- No Correlation, RCA-ranking, Memory, Documentation, Critic, Evaluation,
  GitHub, Database, or Monitoring/Logging agents. Just the six from the
  chain above.
- No `pgvector`, no RAG, no semantic memory. RCA text is written to the
  events log and to S3; that's it.
- No PagerDuty, Opsgenie, Jira, ServiceNow, Statuspage, Grafana alerting,
  or Datadog. That's Phase 5.5.
- No dashboard. CLI only. Phase 7 is Phase 7.
- No real auth. `X-Sentinel-Operator` header is a stub per ADR 0006 §4.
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
    tenancy.py                 single hardcoded tenant id, helper for scoping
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
     supervisor
          │
          ▼
       planner
          │
          ▼
      kubernetes  ◄────────────┐
          │                    │
          ▼                    │  (only if plan says "gather more")
     supervisor ────────────────┘
          │
          ▼
        risk          ── interrupt() ──► [operator via CLI/API]
          │                                     │
          │◄──────── Command(resume=...) ───────┘
          │
     ┌────┴────┐
     ▼         ▼
 automation    END           (rejection: skip automation, go straight to
     │                        RCA sink with status=failed_awaiting_human)
     ▼
verification
     │
     ▼
   [RCA sink]
     │
     ▼
       END
```

**Supervisor is visited twice.** First to route from the trigger to the
planner; second to decide whether the Kubernetes agent's evidence is
enough or another investigation loop is needed. In Phase 1 the "loop
again" branch is a stub — the supervisor always proceeds to the risk
node after one Kubernetes pass. The stub exists so that Phase 2's real
Correlation/RCA agents slot into the same shape without a graph rewrite.

**The RCA sink** is a single node (`documentation` in Phase 3+) that in
Phase 1 does the minimum: writes a plain-text RCA to the events log and
to S3, emits `RCAGenerated`, `IncidentClosed`, `MemoryUpdated`. Full RCA
generation is Phase 3.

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
- **Side effects:** none in Phase 1. The Supervisor writes no aggregate row,
  so — per the rule that the node writing the row emits the event — it emits
  nothing. Routing only.
- **MCP tools:** none.
- **Invariants:**
  - Never calls the LLM in Phase 1 (routing is deterministic).
    Phase 2 changes this.
  - Never proposes remediations. That's the risk node.

### 4.2 Planner

- **Input:** `IncidentState` with `trigger`.
- **Output:** `IncidentState` with `plan` set.
- **Side effects:** creates a row in `plans`; emits `PlanGenerated` in the
  same transaction (the Planner is the only node that emits it).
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
  - Every tool call and its result is persisted before returning.
  - Uses LangGraph's `create_react_agent` inside this node for the
    multi-tool autonomous sub-loop (ADR 0001 amendment) — the supervisor
    only sees one node finish.
  - Failed MCP calls become error-payload evidence rows, not exceptions,
    because a partial investigation is more useful than an aborted one
    (`ToolNode(handle_tool_errors=True)`).

### 4.4 Risk (with human interrupt)

- **Input:** `IncidentState` with `evidence`.
- **Output:** `IncidentState` with `hypothesis`, `proposed_action`, and
  `approval` set.
- **Side effects:**
  - Writes one `hypotheses` row.
  - Emits `HypothesisGenerated`.
  - Calls `interrupt()` with the structured approval payload.
  - After resume: writes the decision to the `approvals` row that the API
    layer created when the interrupt was caught. Emits `ApprovalGranted`
    or `ApprovalRejected`.
- **MCP tools:** none. Reasoning-only node.
- **Invariants:**
  - The approval payload passed to `interrupt()` must contain every field
    named in ADR 0004's `approvals` table: proposed_action, reason,
    expected_impact, risk_score, rollback_plan, verification.
  - Risk score is in [0.0, 1.0]. Phase 1 rule: score > 0.0 always pauses
    (every write requires approval). Automatic-approval below a
    threshold is a Phase 8 concern, not Phase 1.

### 4.5 Automation

- **Input:** `IncidentState` with `approval.decision == "approved"`.
- **Output:** `IncidentState` with `remediation_result` set.
- **Side effects:**
  - Writes one `remediations` row.
  - Emits `RemediationExecuted` with the tool call's output.
- **MCP tools:** **`k8s-mcp-write` only.** Scoped by RBAC (ADR 0003) to
  the `online-boutique` namespace for Phase 1.
- **Invariants:**
  - Called only when the graph resumed with `approved`. If the approval
    was rejected, this node is skipped entirely.
  - One remediation action per invocation. No multi-step
    "restart pod then scale deployment" chains — that's a Phase 3
    concern, needs its own risk assessment for each step.

### 4.6 Verification

- **Input:** `IncidentState` with `remediation_result`.
- **Output:** `IncidentState` with `verification_result` set.
- **Side effects:** writes one `verifications` row; emits
  `VerificationSucceeded` or `VerificationFailed`.
- **MCP tools:** `k8s-mcp-readonly` (checks the pod is running, no
  restarts, etc.).
- **Invariants:**
  - Checks are declared in the approval's `verification` field (from
    the risk node). The verification node runs those checks and no
    others. Drift between "what was promised" and "what was checked" is
    a semantic gap this constraint closes.

### 4.7 RCA sink

- **Input:** `IncidentState` fully populated.
- **Output:** `IncidentState` unchanged; sets `incidents.status` to
  `closed` (or `failed_awaiting_human` on rejection paths).
- **Side effects:**
  - Writes a plain-text RCA to `events` and to
    `s3://<bucket>/rca/{tenant_id}/{incident_id}.md`.
  - Emits `RCAGenerated`, `IncidentClosed`, `MemoryUpdated`.
- **MCP tools:** none. LLM produces the plain-text RCA.
- **Invariants:**
  - Never fails the incident. If the LLM errors here, the sink writes a
    "RCA generation failed, see event log for details" placeholder and
    still closes the incident.

---

## 5. Event flow

Every event from the flow below is written to the `events` table in the
same transaction as its underlying state change (ADR 0004 outbox
pattern). The relay task publishes to subscribed egress adapters and
in-process subscribers.

**Alert-triggered happy path:**

```
AlertReceived            (alertmanager ingester)
IncidentCreated          (alertmanager ingester)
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

**Verification failed path:** `VerificationFailed → RCAGenerated →
IncidentClosed(status=failed) → MemoryUpdated`. Phase 1 stops here. The
Correlation-agent-driven "try again with a different remediation" loop
is a Phase 2+ concern.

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
- Automated backups: 7-day retention.
- Deletion protection: enabled.
- No public accessibility.
- Password stored in AWS Secrets Manager; the RDS resource references
  it, the Kubernetes deployment pulls it via ExternalSecrets (a small
  addition to `k8s/security/` in this phase).

Multi-AZ, PostgresSQL parameter tuning, read replicas — Phase 8 hardening.

### 6.2 Migration `0001_phase1_core.sql`

Implements exactly the schema from ADR 0004 (as amended for manual
incidents). One file, applied via Alembic. No changes to the schema
during Phase 1 — if we discover a gap during implementation, that's a
new ADR and a `0002_*.sql`.

I'm not restating the DDL here; it's in ADR 0004 verbatim. Claude Code
should copy that DDL into the migration file exactly, add an `alembic
revision` header, and add a `DROP` block for `downgrade()`. If any DDL
statement in ADR 0004 fails on Postgres 16, that's a chat conversation
(possibly a small ADR amendment), not a silent local fix.

### 6.3 Data seeding

One tenants row on migration:

```sql
INSERT INTO tenants (id, name)
VALUES ('00000000-0000-0000-0000-000000000001'::UUID, 'default')
ON CONFLICT DO NOTHING;
```

That UUID is the value of `SENTINEL_DEFAULT_TENANT_ID` in `config.py`.

---

## 7. API endpoints

Route table. Request/response shapes are pydantic models in
`api/routes/*.py`. All routes require the `X-Sentinel-Operator` header
in Phase 1.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/alerts/alertmanager` | Alertmanager webhook receiver |
| `POST` | `/incidents` | Create a manual incident |
| `POST` | `/incidents/{id}/attachments` | Get presigned S3 URL for upload |
| `GET`  | `/incidents` | List incidents (filterable) |
| `GET`  | `/incidents/{id}` | Get one, with linked children |
| `GET`  | `/approvals` | List pending approvals |
| `GET`  | `/approvals/{id}` | Get one, with incident context |
| `POST` | `/approvals/{id}/decide` | Record decision, resume graph |
| `GET`  | `/healthz` | Liveness (returns 200 always if the process is up) |
| `GET`  | `/readyz` | Readiness (DB + K8s MCP reachable) |

`/healthz` and `/readyz` are separate on purpose — Kubernetes needs to
distinguish "process is up" from "process is ready to serve." The
distinction matters during the resume-interrupted-threads startup phase
(section 8): the pod is live but not ready until that scan completes.

---

## 8. Testing strategy

Three tiers. All three run in CI.

**Unit tests** (`agents/tests/unit/`): every module. Mock every network
call. Runtime under 30s for the whole suite. This is where node
contracts get proved: a fake state → run the node → assert the state
change and the emitted events.

**Integration tests** (`agents/tests/integration/`): real Postgres via
testcontainers. Real ingesters, real outbox relay, real event dispatch.
Mocked LLM (`FakeMessagesListChatModel` from the Phase 0 tests) and
mocked K8s MCP. Runtime under 3 minutes for the whole suite. This is
where "the graph actually runs end to end with real DB state" gets
proved.

**E2E tests** (`agents/tests/e2e/`): tagged `@pytest.mark.e2e`, opt-in
(`pytest -m e2e`), not in the default CI job. Talks to a real EKS
cluster and a real Anthropic API. This is the tier that runs the
acceptance-criteria scenario in section 9. Not run on every PR — it
costs money and needs credentials. Run as a nightly job or manually
before merging a big change.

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

**Phase 1 is done when this scenario runs end-to-end against the real
Phase 0 EKS cluster:**

1. Apply the `cartservice-pod-failure.yaml` Chaos Mesh manifest from
   `k8s/chaos-mesh/`.
2. The cartservice pod fails and stays down.
3. An existing Alertmanager rule (added in this phase to
   `k8s/observability/`) fires and posts to
   `POST /alerts/alertmanager`.
4. The Supervisor → Planner → Kubernetes chain runs. The Kubernetes
   agent uses `k8s-mcp-readonly` to describe the pod, list recent
   events, and pull the last 100 lines of the previous container's
   logs. It records 3-5 evidence rows.
5. The Risk agent proposes a remediation (delete the pod so its
   Deployment recreates it) with a risk score, rollback plan, and
   verification checks. Calls `interrupt()`.
6. A Slack message posts to `#sentinel-approvals` with the summary and
   a link back.
7. The operator runs:
   ```
   sentinel approvals pending
   sentinel approvals show <id>
   sentinel approvals decide <id> --approve --notes "OK"
   ```
8. The Automation agent uses `k8s-mcp-write` to delete the pod.
9. The Verification agent confirms the pod is Running again.
10. The RCA sink writes a plain-text RCA to the events log and to S3.
11. The incident row transitions to `status=closed`.
12. Running `sentinel incidents show <incident_id>` prints the full
    incident with all linked children.

**Rejection scenario:** repeat, but at step 7 use `--reject`. Steps 8-9
are skipped; step 10 still runs; step 11 sets status to
`failed_awaiting_human`.

**Manual-trigger scenario:** the same investigation runs starting from
`sentinel incidents report` with `--severity sev3 --suspected-service
cartservice`. Everything from step 4 onward is identical.

Three scenarios, all working live. That's Phase 1 done.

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

## 11. What Claude Code should do first

**The concrete, PR-sized execution plan lives in
`docs/phase-1/task-breakdown.md`.** That file is the source of truth for
ordering, chunk boundaries, per-chunk tests, what the operator applies,
and the decisions to resolve in chat before each chunk starts. This
section states the ordering *principle* the breakdown follows.

The original ordering here optimized for *shortest path to something
running*, which assumed same-machine execution. Under the agreed
**write-here / apply-there** split — Claude Code produces reviewable
artifacts; the operator runs everything that costs money or touches real
infrastructure — the right optimization is **shortest path to something
Claude Code can validate offline.** So:

- **Offline-testable code first** — provable with unit tests +
  testcontainers Postgres, no cloud, no live cluster.
- **Cloud artifacts written but not applied** — Terraform (`rds.tf`,
  `s3.tf`), Helm values (`k8s/mcp-servers/`), and K8s manifests are
  produced as reviewable files; the operator applies them when a chunk
  actually needs them live.
- **MCP + live-cluster work deferred** to the chunk that builds the
  Kubernetes node, not up front.

The six chunks, in order:

1. **Foundations** — `config.py`, `tenancy.py`, `db/engine.py`,
   `db/models.py`, `db/repository.py`, migration `0001_phase1_core.sql`.
   `rds.tf` + `s3.tf` written but not applied.
2. **Events** — `events/envelope.py` + `catalog.py` + `outbox.py` +
   `relay.py`, the in-process subscriber registry + `egress/base.py`,
   `graph/state.py`, and the events retention/cleanup job.
3. **Investigation nodes + MCP** — `mcp/kubernetes.py`, the supervisor /
   planner / kubernetes nodes, a partial `graph/builder.py`, and the
   `k8s/mcp-servers/` Helm artifacts (written, not applied).
4. **Decision nodes + full graph** — risk (with `interrupt()`),
   automation, verification, RCA sink, and the completed `graph/builder.py`
   compiled with the checkpointer.
5. **API + CLI + integrations** — `api/app.py` + routes + startup routine,
   the alertmanager + manual ingesters, the Slack egress adapter, the
   `sentinel` CLI, and the `k8s/observability/` Alertmanager rule.
6. **E2E + deploy** — the three §9 acceptance scenarios, ExternalSecrets,
   RDS rotation, and the operator's apply/run of all live infrastructure.

Bring anything ambiguous back to chat. Don't invent architecture inside
the implementation.
