# Phase 1 — Task Breakdown (PR-sized chunks)

**Status:** All six chunks implemented. Chunk 6's live acceptance ran on real
EKS, after which the remediation behavior was advanced past the original
skeleton (ADRs 0011–0013 — intelligent diagnose/remediate-or-recommend, capped
loop, hardening). Remaining to close Phase 1 to the letter: a live Alertmanager
rule + a live Slack notification (§9 of `design.md`). Memory was deliberately
deferred to Phase 4. See `design.md` (updated to match the build) and ADRs
0010–0013 for what actually shipped.
**Companion to:** `docs/phase-1/design.md` (the implementation contract)

This file slices Phase 1 into six independently reviewable, independently
mergeable chunks. It exists because Phase 1 is a ~3-week build that will
span multiple Claude Code sessions, and both surfaces (chat + Claude Code)
need a shared map of what's done, what's in flight, and where the session
seams land.

## Ordering principle

The design doc's §11 was written optimizing for *shortest path to something
running*, which assumed same-machine execution. Given the agreed
**write-here / apply-there** split (Claude Code produces artifacts; the
operator runs everything that costs money or touches real infra), the right
optimization is **shortest path to something Claude Code can validate
offline**. So:

- **Offline-testable code first** — anything provable with unit tests +
  testcontainers Postgres, no cloud, no live cluster.
- **Cloud artifacts written but not applied** — Terraform, Helm values,
  K8s manifests are produced as reviewable files; the operator applies
  them when a chunk actually needs them live.
- **MCP + live-cluster work deferred** until the node that needs it is
  being built (chunk 3), not up front.

## How to read a chunk

Each chunk states:

- **In it** — the files/behavior that land.
- **Tests** — what proves it, and at which tier.
- **Operator applies before merge** — what *you* run before the PR is
  mergeable. "Nothing" means Claude Code can fully validate it offline.
- **Decisions needing chat approval before starting** — resolve these in
  one chat round *before* the chunk begins, so no assumption gets made
  that later has to be unwound.

A chunk is not started until its decisions are resolved in chat.

---

## Chunk map (at a glance)

| # | Title | Merge gate | Live infra needed to merge |
|---|---|---|---|
| 1 | Foundations: config, tenancy, DB models + migration | offline | none (testcontainers) |
| 2 | Events: envelope, catalog, outbox, relay, state | offline | none (testcontainers) |
| 3 | Investigation nodes + MCP client + Helm artifacts | offline | none to merge; MCP install to hand-verify |
| 4 | Decision nodes + full graph + interrupt/resume | offline | none (testcontainers + fake LLM) |
| 5 | API + CLI + ingesters + Slack egress | offline | none to merge; Slack app to demo |
| 6 | E2E, deploy, cleanup job, infra apply | live | RDS + S3 + MCP + Alertmanager rule |

Chunks 1–5 are all offline-mergeable. Chunk 6 is the only one that
*requires* live infrastructure to close, because it is the
acceptance-criteria run.

---

## Chunk 1 — Foundations: config, tenancy, DB models + migration

**In it**
- `sentinel/` package skeleton + `__init__.py`.
- `config.py` — `pydantic-settings` config: `DATABASE_URL`,
  `SENTINEL_TENANT_ID`, `SENTINEL_TENANT_NAME`, `S3_BUCKET`,
  `SLACK_WEBHOOK_URL`, `ANTHROPIC_API_KEY`, MCP server URLs, LangSmith env
  (already set in Phase 0 — read, don't re-add).
- `tenancy.py` — deployment tenant identity (SHIC — ADR 0015) sourced from
  `SENTINEL_TENANT_ID` / `SENTINEL_TENANT_NAME`, plus a `tenant_scoped`
  helper the repository layer builds on (ADR 0004 §1). Under SHIC each
  deployment is single-tenant; RLS enforcement at the database lands with
  P0a (ADR 0017).
- `db/engine.py` — async SQLAlchemy engine + session factory.
- `db/models.py` — ORM models mirroring **every** table in ADR 0004
  (tenants, incidents, manual_reports, manual_report_attachments, plans,
  evidence, hypotheses, approvals, remediations, verifications, events).
- `db/repository.py` (new, not in the design's file list but implied by
  §2's "every DB access goes through a repository function") — the
  `tenant_scoped` mixin + per-aggregate repository functions. Raw SQL
  stays out of here; it lives only in the migration.
- `db/migrations/env.py` + `versions/0001_phase1_core.sql` — the ADR 0004
  DDL copied verbatim, wrapped in an Alembic revision with a `downgrade()`
  DROP block, plus the `tenants` seed row (design §6.3).
- **Written-not-applied infra:** `infra/aws/rds.tf` and `infra/aws/s3.tf`
  (S3 bucket for RCA + attachments), plus the Secrets Manager + KMS wiring
  from design §6.1. Reviewable only; you apply in chunk 6.

**Tests**
- Unit: config loads/validates; `tenant_scoped` injects `tenant_id` into
  a query; every ORM model instantiates and maps to the right table.
- Integration (testcontainers Postgres): run `0001_phase1_core.sql`
  forward + backward; basic repository CRUD round-trips for incidents +
  one child table; verify the unique constraint on the alertmanager
  fingerprint (design §10) and the `approvals` partial index.

**Operator applies before merge:** nothing. Fully offline via
testcontainers. `rds.tf` / `s3.tf` are reviewed as code here and applied
later.

**Decisions needing chat approval before starting**
1. **DB driver.** LangGraph's `AsyncPostgresSaver` (chunk 4) is
   `psycopg` (v3) based. To avoid running two drivers, I propose
   SQLAlchemy async also on `psycopg` v3 (not `asyncpg`), one
   `DATABASE_URL` shared by ORM + checkpointer. Agree?
2. **Migration mechanics.** Design §6.2 says "applied via Alembic" but
   the file is `0001_phase1_core.sql`. I propose a Python Alembic revision
   whose `upgrade()` is `op.execute(<the .sql file contents>)` and
   `downgrade()` drops in reverse dependency order — keeps the DDL
   verbatim from ADR 0004 while staying inside Alembic's version table.
   Agree, or do you want native Alembic ops (which would paraphrase the
   DDL and risk drift from the ADR)?
3. **Testcontainers in CI.** Integration tier needs Docker on the CI
   runner. Confirm the CI runner has Docker, or I gate the integration
   tier behind a marker that only runs where Docker exists (unit tier
   stays always-on).

---

## Chunk 2 — Events: envelope, catalog, outbox, relay, state

**In it**
- `events/envelope.py` — the versioned `Event` envelope (ADR 0004
  §Event envelope): `event_id`, `event_type`, `event_version`,
  `tenant_id`, `correlation_id`, `aggregate_type`, `aggregate_id`,
  `occurred_at`, `payload`, `metadata`.
- `events/catalog.py` — concrete event types + typed payloads for the
  full Phase 1 flow (design §5): `AlertReceived`,
  `IncidentReportedManually`, `IncidentCreated`, `PlanGenerated`,
  `EvidenceCollected`, `HypothesisGenerated`, `ApprovalRequested`,
  `ApprovalGranted`, `ApprovalRejected`, `RemediationExecuted`,
  `VerificationSucceeded`, `VerificationFailed`, `RCAGenerated`,
  `IncidentClosed`, `MemoryUpdated`.
- `events/outbox.py` — write-in-transaction helper: inserts the event row
  in the *same* transaction as the domain write (ADR 0004 §3).
- `events/relay.py` — background async task, `SELECT ... FOR UPDATE SKIP
  LOCKED`, in-process dispatch, `published_at` marking (ADR 0004 §Outbox
  relay).
- In-process subscriber registry + `egress/base.py` `EgressAdapter`
  Protocol (ADR 0005) so the relay has a subscription surface to dispatch
  to (no concrete adapter yet — Slack is chunk 5).
- `graph/state.py` — the `IncidentState` TypedDict + all referenced
  pydantic models (`TriggerRef`, `Plan`, `EvidenceRef`, `Hypothesis`,
  `ProposedAction`, `ApprovalDecision`, `RemediationResult`,
  `VerificationResult`). Pointers, not blobs (design §3.1).
- **Events retention/cleanup job** (ADR 0004 §Consequences: "small piece
  of Phase 1 work, not deferred") — 90-day retention, archive-to-S3 hook
  stubbed. Lives here because it's events-domain.

**Tests**
- Unit: envelope round-trips JSON and dispatches on `(event_type,
  event_version)`; each catalog event constructs with its required
  payload fields; outbox helper refuses to write outside a transaction.
- Integration (testcontainers Postgres): relay picks up unpublished rows,
  marks them published, and — the important one — the `FOR UPDATE SKIP
  LOCKED` behavior under two concurrent relay loops (no double-mark, no
  starvation); at-least-once redelivery on simulated crash-between-
  dispatch-and-mark; consumer idempotency on duplicate `event_id`.

**Operator applies before merge:** nothing. Offline via testcontainers.

**Decisions needing chat approval before starting** — *this is the chunk
you flagged; resolving these in one round here saves an unwind later:*
1. **Subscriber-failure semantics.** ADR 0004 has a single `published_at`
   column (all-or-nothing per event across all in-process subscribers).
   Proposal: if any subscriber raises during dispatch, do **not** mark the
   event published; the whole batch is retried next loop; already-
   succeeded subscribers re-receive it and dedupe on `event_id` (the ADR's
   stated at-least-once contract). The alternative — mark published anyway
   and drop the failed delivery — trades the ADR's durability guarantee
   for liveness. I recommend the first. Confirm?
2. **Poison-event handling.** With retry-whole-batch, one permanently-
   failing subscriber blocks the batch forever. Proposal: a max-attempt
   counter in `metadata`; after N attempts, log an error, emit a
   `RelayDeliveryFailed` internal event, and mark published to unblock the
   batch (dead-letter semantics). Acceptable for Phase 1, or do you want
   the batch to hard-block until a human intervenes?
3. **Relay cadence + batch size.** Proposal: poll every 1s, batch 100
   (matches the ADR's example query). Fine, or different?
4. **Cleanup job trigger.** Proposal: an in-process periodic task (daily),
   same process as the relay, not a separate CronJob in Phase 1. Agree, or
   do you want it as a K8s CronJob artifact instead?

---

## Chunk 3 — Investigation nodes + MCP client + Helm artifacts

**In it**
- `mcp/kubernetes.py` — clients for the two K8s MCP servers over
  in-cluster HTTP (ADR 0003 §Implementation notes). Read-only client and
  write client are *separate objects*; the read-only client has no handle
  to the write server (the strong read-only-by-default posture, design
  §4.3).
- `graph/nodes/supervisor.py` — deterministic routing, no LLM (design
  §4.1). Emits `IncidentCreated` on entry; the twice-visited stub that
  always proceeds to risk after one K8s pass (design §3.2).
- `graph/nodes/planner.py` — LLM plan, ≤3 steps, each naming one MCP tool;
  one re-prompt on a vague step, then error (design §4.2).
- `graph/nodes/kubernetes.py` — the multi-tool investigation sub-loop
  using `k8s-mcp-readonly` only; one `evidence` row + `EvidenceCollected`
  event per tool call (design §4.3).
- A **partial** `graph/builder.py` that assembles START → supervisor →
  planner → kubernetes → END, so this subchain is runnable and testable in
  isolation. Chunk 4 extends it into the full graph.
- **Written-not-applied artifacts:** `k8s/mcp-servers/` — Helm values (or
  a thin wrapper chart) for `k8s-mcp-readonly` and `k8s-mcp-write`, with
  the ServiceAccounts + RBAC scoping from ADR 0003 (read-only: cluster-wide
  get/list/watch on the named kinds; write: `online-boutique`-namespaced
  restart/scale/patch). You `helm install` these when we hand-verify.

**Tests**
- Unit: each node with a fake `IncidentState`, `FakeMessagesListChatModel`
  for the LLM, mocked MCP client → assert state change + emitted events +
  DB rows written. Planner's ≤3-step and re-prompt-then-error paths.
  Kubernetes node persists every tool call before returning (design §4.3
  invariant).
- Integration (testcontainers Postgres, mocked LLM + mocked MCP): the
  investigation subchain runs START→...→END with real DB state and real
  outbox writes.

**Operator applies before merge:** nothing to *merge* (all mocked). To
**hand-verify** `mcp/kubernetes.py` against real servers (design §11
step 5), you `helm install` the two releases from `k8s/mcp-servers/` into
`sentinel-system`. That's a verification checkpoint, not a merge gate — we
can merge on mocked tests and hand-verify before chunk 6.

**Decisions needing chat approval before starting**
1. **Kubernetes node autonomy mechanism.** Design §4.3 and ADR 0001 say
   "uses the Claude Agent SDK inside this node" for the multi-tool
   sub-loop, but `CLAUDE.md` says *no direct `anthropic` imports outside
   the raw Phase 0 exercise; provider-swappable via `langchain-anthropic`*.
   These are in tension. I need one resolved answer: (a) LangGraph's
   prebuilt `create_react_agent` with `langchain-anthropic` + MCP tools
   (stays inside the langchain contract), or (b) the Claude Agent SDK as a
   deliberate exception for this node. I recommend (a) unless you
   specifically want the Agent SDK's loop. This is the biggest open
   decision in the phase — worth settling before chunk 3.
2. **MCP-to-LangChain bridge.** To expose MCP tools to a langchain agent I
   propose `langchain-mcp-adapters` (streamable-HTTP client). New
   dependency — approve adding it, or name a preferred bridge.
3. **Wrapper chart vs raw values.** `k8s/mcp-servers/` as a thin umbrella
   chart wrapping the upstream OCI chart, or just per-release `values.yaml`
   + install instructions? I lean umbrella chart for reproducibility.

---

## Chunk 4 — Decision nodes + full graph + interrupt/resume

**In it**
- `graph/nodes/risk.py` — writes `hypotheses` row, emits
  `HypothesisGenerated`, builds the full approval payload (every ADR 0004
  `approvals` field), calls `interrupt()` (ADR 0006 §1); on resume writes
  the decision to the approval row and emits `ApprovalGranted` /
  `ApprovalRejected` (design §4.4).
- `graph/nodes/automation.py` — `k8s-mcp-write` only, one action per
  invocation, skipped entirely on rejection (design §4.5).
- `graph/nodes/verification.py` — runs exactly the checks named in the
  approval's `verification` field (design §4.6).
- `graph/nodes/rca_sink.py` — plain-text RCA to `events` + S3, emits
  `RCAGenerated` / `IncidentClosed` / `MemoryUpdated`, never fails the
  incident (design §4.7).
- Complete `graph/builder.py` — full graph with the risk→{automation, END}
  branch, compiled with `AsyncPostgresSaver`, thread id
  `{tenant_id}:{incident_id}` (design §3.3).

**Tests**
- Unit: each node (fake state, fake LLM, mocked MCP) → state + events +
  DB. Risk node's interrupt payload contains every required field; risk
  score in [0,1]; score>0 always pauses. Automation skipped on rejection.
  Verification only runs declared checks. RCA sink writes a placeholder on
  LLM error and still closes.
- Integration (testcontainers Postgres, fake LLM, mocked MCP): the **full**
  graph runs happy-path to a pause at `interrupt()`, the checkpointer holds
  state, a simulated resume with `Command(resume={"decision":"approved"})`
  drives automation→verification→sink→closed; the rejection resume drives
  the skip path to `failed_awaiting_human`; the verification-failed path to
  `failed`.

**Operator applies before merge:** nothing. The whole graph is provable
offline with testcontainers + fake LLM + mocked MCP — this is exactly the
"no-LLM test mode" ADR 0006 §Consequences calls for.

**Decisions needing chat approval before starting**
1. **Where the `approvals` row is created.** Design §4.4 says the API
   layer writes the approval row "when the interrupt was caught," and the
   risk node updates it on resume. That means the row's *creation* is
   API-side (chunk 5), but chunk 4's integration tests need something to
   drive resume. Proposal: the risk node emits `ApprovalRequested` with
   the full payload; a thin resume-driver in the test harness stands in for
   the API. Confirm the create-in-API / update-in-node split so I build the
   node against the right contract.
2. **Verification check vocabulary.** The approval's `verification` field
   is free text in ADR 0004 but the verification node has to *execute* it.
   Proposal: a small structured check schema (e.g.
   `[{"kind":"pod_running","target":...}]`) carried inside that field for
   Phase 1's one remediation, rather than parsing prose. Agree?

---

## Chunk 5 — API + CLI + ingesters + Slack egress

**In it**
- `api/app.py` — FastAPI factory hosting the graph runtime in-process
  (ADR 0006 §2); routers mounted under `/v1` (design §10).
- `api/routes/alerts.py`, `incidents.py`, `approvals.py` — the full route
  table (design §7 / ADR 0006 §API contract). The risk node (not the API)
  writes the `approvals` row before it interrupts (ADR 0006 amendment); the
  API catches the interrupt and serves the already-persisted row, and
  `/approvals/{id}/decide` resumes the graph, returning 202.
- `api/startup.py` — the resume-interrupted-threads scan: marks stale
  threads `resumeable=True`, does *not* auto-resume (design §8).
- `ingesters/alertmanager.py` + `ingesters/manual.py` (`Ingester`
  Protocol, ADR 0005), with the fingerprint idempotency from design §10.
- `egress/slack.py` — subscribes to `ApprovalRequested`, posts to
  `#sentinel-approvals` with a link back to `sentinel approvals show <id>`
  (ADR 0006 §Consequences).
- `cli/main.py` + `commands/approvals.py` + `commands/incidents.py` — the
  six commands (ADR 0006 §3), pure HTTP client, never touches Postgres or
  the graph.
- **Written-not-applied artifact:** `k8s/observability/` Alertmanager rule
  that fires on the cartservice failure and posts to
  `/v1/alerts/alertmanager` (design §9 step 3).

**Tests**
- Unit: each ingester normalizes a sample payload to an `IncidentTrigger`;
  fingerprint dedup; Slack adapter formats the message + calls the webhook
  (mocked HTTP); CLI commands render API responses.
- Integration (testcontainers Postgres, fake LLM, mocked MCP): API in
  "no-LLM mode" (ADR 0006 §Consequences) — POST an alert → incident runs to
  the interrupt → `GET /v1/approvals?status=pending` shows it →
  `POST /v1/approvals/{id}/decide` resumes → incident closes. CLI driven
  against the same test API. `readyz` vs `healthz` behavior during the
  startup scan.

**Operator applies before merge:** nothing to merge (Slack mocked). To
**demo** the real Slack push you create the Slack app + webhook (account/
app creation is on the do-not-do list for Claude Code) and set
`SLACK_WEBHOOK_URL`. Not a merge gate.

**Decisions needing chat approval before starting**
1. **Where the API process runs for the acceptance run.** The graph host
   must reach the in-cluster MCP Services. Options: (a) run the API as an
   in-cluster `Deployment` in `sentinel-system` (needs a container image +
   manifest — more chunk-6 work), or (b) run it locally against a
   `kubectl port-forward` to the MCP Services for Phase 1's single-operator
   demo. I lean (b) for Phase 1 (less to build, matches "walking
   skeleton"), with (a) as a Phase 2+ hardening. Which do you want? This
   decides whether chunk 6 includes an app image + Deployment.
2. **CLI framework.** ADR 0006 §3 says "Typer or Click." I propose Typer
   (thin layer over Click, better typing ergonomics, matches our mypy-
   strict posture). Object?
3. **Slack transport.** ADR 0005 says "MCP for messaging + custom webhook
   for interactivity," but Phase 1 egress is notification-only (no
   interactive buttons). Proposal: a plain incoming-webhook POST for
   Phase 1, deferring the Slack MCP + interactivity to when we actually
   need buttons. Agree, or wire the Slack MCP now?

---

## Chunk 6 — E2E, deploy, cleanup job, infra apply

**In it**
- `tests/e2e/` — the three §9 scenarios (happy path, rejection, manual
  trigger), tagged `@pytest.mark.e2e`, opt-in, not in default CI.
- ExternalSecrets addition to `k8s/security/` pulling the RDS password
  from Secrets Manager (design §6.1).
- RDS Secrets-Manager-managed rotation enabled in `rds.tf` (design §10).
- Any final wiring the acceptance run surfaces (this is the iteration
  buffer — if the migration or a manifest needs a tweak once it hits real
  Postgres/EKS, it lands here).
- **If chunk 5 decision (1) picks in-cluster:** the app container image +
  `Deployment` manifest.

**Tests**
- E2E (live EKS + real Anthropic): the full §9 acceptance criteria. This
  is the tier that proves Phase 1 done.

**Operator applies before merge — this is the live chunk:**
1. `terraform apply` for `rds.tf` + `s3.tf` (+ Secrets Manager, KMS).
2. `helm install` the two MCP releases from `k8s/mcp-servers/`.
3. `kubectl apply` the Alertmanager rule (`k8s/observability/`),
   ExternalSecrets, and (if in-cluster) the app Deployment.
4. Run the Alembic migration against the real RDS.
5. Create the Slack app + webhook; set env.
6. Run `pytest -m e2e`.

**Decisions needing chat approval before starting**
1. Confirm the RDS instance is applied and reachable, and the migration
   ran clean against real Postgres 16 (design §6.2 flags that any DDL that
   fails on 16 is a chat conversation, not a silent fix).
2. Any deviation the earlier chunks' real-infra runs surfaced.

---

## Session seams

- **Chunk 1** starts the next session, once its three decisions are
  resolved here.
- Chunks 2–5 are each a clean session boundary: offline-mergeable, so a
  session can end with a green PR.
- **Chunk 6** is the only session that needs live infra in the loop and
  should be scheduled when you can apply + run alongside.

Bring anything ambiguous back to chat. No architecture invented inside the
implementation.
