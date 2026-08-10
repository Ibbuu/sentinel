# ADR 0006 — Human-approval interrupt mechanics (Phase 1 CLI, dashboard in Phase 7)

**Status:** Accepted (Phase 1)
**Date:** 2026-08
**Amended:** 2026-08 (during chunk 4) — the approval row is created by the
risk node (not the API), and `interrupt()` carries a lightweight reference
(not the full payload). The pause/resume mechanism, the API-as-graph-host
decision, and the CLI contract are all unchanged. See *Amendment (approval
row ownership + lightweight interrupt payload)* below.

## Context

The Risk & Approval agent pauses the LangGraph execution before any
write-scoped remediation — that's the "read-only investigation by default,
approval required before any write" principle from `CLAUDE.md` and ADR
0003. Phase 1 has to make that concrete: how does the graph pause, what
does the operator see, how do they respond, and how does the graph resume?

Three things this ADR decides:

1. The LangGraph pause / resume mechanism.
2. The operator interface for Phase 1 (CLI) and how it swaps out for the
   dashboard in Phase 7 without changing the graph or the API.
3. The interface between the CLI, the API, and the LangGraph runtime.

## Decisions

### 1. Use LangGraph's `interrupt()` primitive, not `interrupt_before`

LangGraph offers two pause mechanisms: `interrupt_before=[node]` (static,
compile-time — pauses unconditionally before named nodes) and the
`interrupt()` function called from within a node (dynamic, runtime — pauses
only when the code decides to, and passes structured data to the operator).

Use `interrupt()` inside the Risk & Approval agent. Reasons:

- Whether an approval is needed is a decision the Risk agent makes based
  on the risk score of the proposed action — not every remediation should
  pause. `interrupt_before` can't express that.
- `interrupt()` can pass structured data to the caller. (**Superseded — see
  Amendment:** Phase 1 passes a *lightweight* reference `{approval_id,
  summary}`, not the full payload; the approvals row is the single source of
  truth, read back by id.) `interrupt_before` just pauses and requires the
  caller to inspect state.
- Resume takes a `Command(resume=<value>)`, so the human's decision flows
  back into the graph as a first-class input — the Automation agent
  receives the approval decision the same way it would receive any other
  input.

### 2. FastAPI as the graph host + API surface; CLI as one client

The LangGraph runtime and the FastAPI application are the same process.
This matters:

- **The `interrupt()` exception is raised inside the process running
  `graph.invoke()`.** That process — the API server — catches it, writes
  the approval request to the `approvals` table (ADR 0004), and moves on.
- **Resuming means calling `graph.invoke(Command(resume=<decision>),
  thread_config)`.** That has to happen in the same runtime that owns the
  checkpointer connection. So the API endpoint `POST
  /approvals/<id>/decide` is the resume point — it records the decision,
  looks up the thread ID from the approval row, and invokes the resume.
- The CLI is just an HTTP client of that API. It never talks to Postgres
  directly, never invokes the graph directly, never handles the
  checkpointer.

This is the boundary that makes the dashboard swap-in clean in Phase 7:
the dashboard is a second HTTP client of the same API, calling the same
endpoints. Nothing in the graph or the API changes when the dashboard
arrives.

### 3. CLI is one command per verb; API is REST-ish; no TUI

Phase 1 CLI commands (all `sentinel <group> <verb>`, standard subcommand
shape via Typer or Click):

```
sentinel approvals pending [--incident <id>]
sentinel approvals show <approval_id>
sentinel approvals decide <approval_id> --approve | --reject [--notes "..."]

sentinel incidents list [--status <s>] [--reporter <me>]
sentinel incidents show <incident_id>
sentinel incidents report                # interactive: prompts for form fields
sentinel incidents attach <incident_id> <file>
```

No terminal UI (curses / Rich full-screen mode). A TUI is fun but is the
wrong investment for Phase 1 — one command per verb keeps the CLI
scriptable, testable, and mirrors the eventual dashboard endpoints
one-to-one. If someone genuinely misses a TUI later, that's a small
optional add.

### 4. CLI discovers pending approvals by polling, not by push

The CLI runs `sentinel approvals pending` on the operator's schedule —
either by hand, or via a shell alias, or on a cron. It hits `GET
/approvals?status=pending`. No LISTEN/NOTIFY, no WebSockets, no long
polling.

Rationale: humans don't need push notifications from a CLI. When the
dashboard arrives in Phase 7, *that's* the surface where real-time
matters — and that's where a WebSocket or Server-Sent-Events layer earns
its complexity. Building push mechanics into a CLI would be
over-engineering the wrong surface.

For the "please notify me when an approval is waiting" story, that's
what the Slack egress adapter (ADR 0005) is for. Slack pushes the
notification; the CLI is the response tool.

## API contract (Phase 1)

The dashboard in Phase 7 will use the same endpoints. Any change here is
a versioning event.

### Approvals

- **`GET /approvals?status=pending&incident=<id>`** — list, filterable.
  Returns approval rows with proposed action, reason, impact, risk score,
  rollback plan, verification. Newest first.
- **`GET /approvals/<id>`** — single approval, full detail plus the
  incident context (linked incident summary, most recent evidence,
  ranked hypotheses).
- **`POST /approvals/<id>/decide`** — body: `{decision: "approved" |
  "rejected", notes?: string}`. On success: writes to `approvals`
  (decided_at, decided_by, decision, decision_notes), emits
  `ApprovalGranted` or `ApprovalRejected` to the event log, calls
  `graph.invoke(Command(resume=<decision>), thread_config)`. Returns
  202 immediately — the resume runs async.

### Incidents

- **`GET /incidents?status=&reporter=`** — list.
- **`GET /incidents/<id>`** — single incident, with linked plan,
  evidence, hypotheses, approvals, remediations, verifications.
- **`POST /incidents`** — body: full manual report form (description,
  suspected service, suspected namespace, severity, tags). Emits
  `IncidentReportedManually` and `IncidentCreated`.
- **`POST /incidents/<id>/attachments`** — returns a presigned S3 PUT URL
  and an attachment metadata row. Client uploads the payload directly to
  S3.

### Auth in Phase 1

Every API call carries an `X-Sentinel-Operator` header identifying the
human. Phase 1 is single-tenant, single-op, so this is a stub — the value
lands in `decided_by` and `reported_by` for audit. Real OIDC-based auth
lands with the dashboard in Phase 7, which is when it actually earns its
complexity.

## End-to-end flow (Phase 1 happy path)

An Alertmanager webhook fires. The API server receives it, writes an
`AlertReceived` event, kicks off a LangGraph run with
`thread_id="{tenant_id}:{incident_id}"`. The Supervisor → Planner →
Kubernetes agent chain investigates. Correlation & RCA agents produce a
hypothesis. Risk agent proposes a remediation (say, restart the
`cartservice` pod). **(Superseded — see Amendment:** the risk node writes
the `approvals` row and emits `ApprovalRequested` in the same transaction as
the hypothesis, *then* calls `interrupt()` with a lightweight reference. The
Slack notification is driven by the `ApprovalRequested` event through the
outbox relay, not by the API. The API server catches the `GraphInterrupt`
and — since the row already exists — simply has the pending approval to
serve.)

The operator runs `sentinel approvals pending`, sees one row. Runs
`sentinel approvals show <id>` to see the full context. Runs `sentinel
approvals decide <id> --approve --notes "yes, this is the OOM we've been
tracking"`. The API server writes the decision to the approval row,
emits `ApprovalGranted`, and calls `graph.invoke(Command(resume={
"decision": "approved", "notes": "..."}), thread_config)`. The Automation
agent receives the approval, calls the write-scoped Kubernetes MCP server
to restart the pod. Verification agent confirms recovery. Documentation
agent writes the RCA. Memory agent stores. Incident closes.

For a **rejected** decision, the graph resumes with `resume={"decision":
"rejected", ...}`; the Automation agent short-circuits, the Documentation
agent writes an RCA that includes "operator rejected the proposed
remediation, incident escalated to human," and the incident closes with
status `failed_awaiting_human`.

## Consequences

**Positive.**
- Clean separation of concerns: graph inside the API, CLI as an HTTP
  client. Phase 7's dashboard is a second client with the same API — zero
  graph or API changes required.
- `interrupt()` gives us structured pause/resume with the full approval
  payload — the operator sees the same data structure the LLM produced,
  no hand-mapping between "state at pause" and "what to show the user."
- The API contract is stable from Phase 1. Every phase after that adds
  endpoints, doesn't change ones already defined.

**Negative / risks.**
- The API server is the graph host, so a restart mid-run means resuming
  from the checkpointer on startup. This works — LangGraph is designed
  for it — but requires a startup routine that scans for interrupted
  threads and prepares them for resume. Explicit work item for Phase 1.
- Polling means the operator has to check. Mitigated by the Slack push;
  the CLI is the response tool, not the discovery tool.
- Single API process is a single point of failure. Fine for Phase 1;
  multi-instance with a coordination layer is a Phase 8 hardening
  concern, not a Phase 1 one.

## Consequences for other components

- **The Slack egress adapter (ADR 0005)** subscribes to
  `ApprovalRequested`. Its message body links back to `sentinel approvals
  show <id>` — the CLI is the actionable surface, Slack is the
  notification surface.
- **The Phase 7 dashboard** implements the exact endpoints listed above,
  plus real-time push (WebSocket/SSE) on top. No change to graph or
  Phase 1 endpoints.
- **CI note:** the API server has to be startable in a "no LLM" test mode
  where all agent nodes are replaced with the FakeMessagesListChatModel
  pattern from the Phase 0 tests. Otherwise API integration tests are
  flaky and expensive.

## Amendment (approval row ownership + lightweight interrupt payload) — 2026-08

Chunk 4 implemented the risk node and surfaced two things the original ADR
got backwards. Both are consequences of LangGraph's actual `interrupt()`
semantics, which the ADR was written before we'd verified.

### 1. The risk node creates the `approvals` row, not the API

The original flow had the API server create the `approvals` row and emit
`ApprovalRequested` when it caught the `GraphInterrupt`. That splits one
logical write across two components and contradicts the rule the rest of the
system follows (chunk 3 onward): **the node that writes the aggregate row
emits the event, in the same transaction.** So the risk node now, before it
pauses:

1. writes the `hypotheses` row and emits `HypothesisGenerated`;
2. writes the pending `approvals` row (`decision = NULL`) and emits
   `ApprovalRequested` — same transaction;
3. calls `interrupt()`.

The Slack notification then rides the `ApprovalRequested` event through the
outbox relay (ADR 0004 + ADR 0005), so the API doesn't post to Slack at all —
one less bespoke code path. The API's role shrinks to: catch the interrupt,
serve the already-persisted pending approval to the operator, and — on
`POST /approvals/{id}/decide` — call `graph.invoke(Command(resume=…))`. The
**decision** is written by the risk node on the resume pass, not by the API
directly; the API triggers the resume, the node records it and emits
`ApprovalGranted` / `ApprovalRejected`.

### 2. `interrupt()` carries a lightweight reference, not the full payload

The original ADR had `interrupt()` carry the full approval payload so the
operator "sees the same data structure the LLM produced." But since the
`approvals` row now exists before the pause, duplicating its contents in the
interrupt payload creates two sources of truth. Phase 1 passes only
`{approval_id, summary}`; the API reads the full row by `approval_id`. The
operator still sees the full structured approval — it just comes from the
row, not the interrupt value.

### 3. Why (the LangGraph semantics that forced this)

LangGraph **re-executes the interrupting node from the top on resume** —
every statement before `interrupt()` runs twice. Creating the approval row in
the node therefore requires idempotency: the risk node queries for an
existing pending approval at the top and skips creation (and the LLM call) on
the resume pass. This is simpler and safer than the original split, and it's
the reason the row must be created *before* the interrupt, not reconstructed
from the interrupt payload afterward.

### What doesn't change

The `interrupt()`-not-`interrupt_before` choice, FastAPI-as-graph-host, the
CLI-as-HTTP-client contract, the API endpoint list, the resume mechanism
(`Command(resume=…)`), and the startup routine for interrupted threads all
stand exactly as written. This amendment only moves *where* the row is
created and *what* the interrupt value carries. `docs/phase-1/design.md §4.4`
already reflects this model; this amendment brings the ADR in line with it.

## References

- [LangGraph — Human-in-the-loop and interrupts](https://reference.langchain.com/python/langgraph/types/interrupt)
- [LangChain blog — Making it easier to build HITL agents with interrupt](https://www.langchain.com/blog/making-it-easier-to-build-human-in-the-loop-agents-with-interrupt)
- ADR 0004 (Incident data model — approvals table shape)
- ADR 0005 (Incident tooling integration strategy — Slack egress)
- Architecture doc §9 (Security & Approval Model)
