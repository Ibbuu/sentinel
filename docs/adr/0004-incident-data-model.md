# ADR 0004 — Incident data model in Postgres

**Status:** Accepted (Phase 1)
**Date:** 2026-08
**Amended:** 2026-08 — first-class manual incident creation added as a peer
of alert-triggered creation. Amendment made in-place because the ADR had
just been drafted and never committed; had it been merged, this would have
been a new ADR superseding it.
**Amended:** 2026-08 — per-subscriber delivery tracking added for the
outbox relay. The `events.published_at` column becomes a derived "all
subscribers delivered" convenience; a new `event_deliveries` table holds
per-`(event_id, subscriber)` state (attempts, next-retry, dead-letter).
Amendment made in-place because chunk 1 shipped without the outbox code,
so no migration is being retroactively changed — the new table ships as
`0002_event_deliveries.sql` alongside the chunk-2 outbox implementation.
See the *Amendment (delivery tracking)* section below.
**Amended:** 2026-08 (during chunk 4 planning) — `approvals.verification`
changes from `TEXT` to `JSONB`, holding a structured list of check
specifications rather than free text. Required by the verification
node's contract in design.md §4.6, which promises that "checks declared
in the approval are the checks the verification node runs; no others" —
an invariant that isn't enforceable if the field is free text. Ships as
`0003_approvals_verification_jsonb.sql`. See the *Amendment
(verification as structured checks)* section below.

## Context

The event catalog in §7 of the architecture doc is a list of names —
`AlertReceived`, `IncidentCreated`, `PlanGenerated`, and so on. Phase 1 has
to make it real: actual Postgres tables that survive process crashes,
carry correlation IDs, publish events reliably to consumers, and are
already shaped to become multi-tenant SaaS later without a migration.

Three things this ADR decides:

1. The table structure for the operational state of record (incidents,
   plans, evidence, hypotheses, approvals, remediations, verifications).
2. The event-publishing mechanism — how "an event happened" becomes "a
   consumer sees it," reliably, without double-publishes or dropped
   messages.
3. Whether to seed `tenant_id` across every table from day one, given the
   stated intent to expand to multi-tenant SaaS eventually.

**On triggers.** Two paths into `IncidentCreated`, both first-class from
Phase 1:

- **Alert-triggered** — Alertmanager fires a rule, we ingest it as an
  `AlertReceived` event, that creates an incident.
- **Manually reported** — an operator submits a rich incident report
  (description, suspected service, severity, tags, attachments) via CLI
  in Phase 1, dashboard in Phase 7. That produces an
  `IncidentReportedManually` event, which also creates an incident.

Both paths must be first-class because a system that only investigates
what Alertmanager fires on is a monitoring reactor, not an SRE assistant.
Real SREs open incidents from user complaints, hunches, and correlated
degradation that no rule caught — treating that flow as an afterthought
would ship a tool that doesn't fit the actual job.

## Decisions

### 1. `tenant_id` on every persisted row from day one

Every row in every table gets `tenant_id UUID NOT NULL`. In Phase 1, all
rows carry the same hardcoded default tenant ID (a constant defined once,
seeded on startup). No user-facing multi-tenancy yet, no tenant management
UI, no per-tenant authentication — those come later.

Cost now: a column and an index per table. Roughly ten lines of code.
Cost of adding it later: a migration touching every table with data in it,
every foreign key, every query, every partial index, every RLS policy —
the kind of week-long project that gets deferred forever. This is the one
piece of SaaS-readiness we're paying for up front because retrofitting it
is disproportionately expensive.

Every query must include `tenant_id` in its `WHERE` clause. In Phase 1 this
is enforced by the SQLAlchemy repository layer (one `tenant_scoped` mixin,
every query is a method on it). In a future phase (post-Phase 7, when real
auth arrives), we'll additionally enable Postgres row-level security so
the enforcement is at the database, not just the ORM.

### 2. Separate tables per aggregate, one shared `events` table for the log

Two-layer model. **Aggregate tables** hold the current state of each domain
concept — one row per incident, one row per plan, etc. **The `events`
table** is the append-only, immutable log of everything that happened —
the event-sourcing view. Both are populated in the same transaction as a
domain change.

This dual model, rather than pure event sourcing (rebuild state from
events on every read) or pure state-based (no event log), because:

- Pure event sourcing over an LLM's decision stream would mean replaying
  every "the model called this tool" event to reconstruct an incident's
  state. That's fine for order books; it's expensive and error-prone for
  agent state where tool call results include large blobs of log lines
  and metrics.
- Pure state-based loses the auditable "what did the agent decide and
  when" trail that's a core value proposition of the whole system. That
  trail is what makes an RCA credible.
- Dual model: aggregates for fast reads and the current picture, events
  for audit, replay, and downstream consumers (dashboard, memory agent).

### 3. Outbox pattern for event publishing

The `events` table also serves as the outbox. Every event is inserted in
the same transaction as its underlying state change — that's what makes
publishing atomic with the domain write, so we never end up with a
committed incident and no `IncidentCreated` event (or vice versa). A
separate relay worker polls unpublished events and delivers them to
downstream consumers (in-process pub/sub in Phase 1; a real broker only if
Phase 8 load testing shows we need one).

The relay uses `SELECT ... FOR UPDATE SKIP LOCKED` so multiple relay
workers can run in parallel without stepping on each other's rows — a
detail worth naming because getting it wrong is how outboxes double-publish
or serialize themselves into a bottleneck.

## Schema (Phase 1)

```sql
-- Tenant scaffolding. Single hardcoded row in Phase 1.
CREATE TABLE tenants (
    id          UUID PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Incidents: the top-level aggregate. Everything else points here.
CREATE TABLE incidents (
    id              UUID PRIMARY KEY,
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    correlation_id  UUID NOT NULL,   -- shared across all events for one incident
    status          TEXT NOT NULL,   -- open | investigating | awaiting_approval |
                                     -- remediating | verifying | closed | failed
    alert_source    TEXT NOT NULL,   -- "alertmanager" | "manual" | future sources
    alert_payload   JSONB NOT NULL,  -- original trigger (alert payload OR manual report ref)
    reported_by     TEXT,            -- operator identifier for manual reports; NULL for alert-triggered
    opened_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at       TIMESTAMPTZ,
    version         INTEGER NOT NULL DEFAULT 1  -- for optimistic locking
);
CREATE INDEX ix_incidents_tenant_status ON incidents (tenant_id, status);
CREATE INDEX ix_incidents_correlation   ON incidents (correlation_id);
CREATE INDEX ix_incidents_reporter      ON incidents (tenant_id, reported_by)
    WHERE reported_by IS NOT NULL;

-- Manual incident reports. One-to-one with an incident when alert_source = 'manual'.
-- Kept in its own table (rather than crammed into incidents.alert_payload) so the
-- submission form's rich structure gets first-class columns, and so attachments
-- have a natural parent to hang off.
CREATE TABLE manual_reports (
    id                UUID PRIMARY KEY,
    tenant_id         UUID NOT NULL REFERENCES tenants(id),
    incident_id       UUID NOT NULL UNIQUE REFERENCES incidents(id),
    description       TEXT NOT NULL,
    suspected_service TEXT,                  -- e.g. "cartservice"
    suspected_namespace TEXT,                -- e.g. "online-boutique"
    severity          TEXT NOT NULL,         -- "sev1" | "sev2" | "sev3" | "sev4"
    tags              TEXT[] NOT NULL DEFAULT '{}',
    submitted_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT valid_severity CHECK (severity IN ('sev1', 'sev2', 'sev3', 'sev4'))
);
CREATE INDEX ix_manual_reports_tenant_incident ON manual_reports (tenant_id, incident_id);
CREATE INDEX ix_manual_reports_severity        ON manual_reports (tenant_id, severity);

-- Attachments for manual reports (log excerpts, screenshots, config dumps).
-- Payload lives in S3; this table holds the pointer + metadata.
CREATE TABLE manual_report_attachments (
    id                UUID PRIMARY KEY,
    tenant_id         UUID NOT NULL REFERENCES tenants(id),
    manual_report_id  UUID NOT NULL REFERENCES manual_reports(id) ON DELETE CASCADE,
    filename          TEXT NOT NULL,
    content_type      TEXT NOT NULL,
    size_bytes        BIGINT NOT NULL,
    s3_key            TEXT NOT NULL,
    uploaded_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_attachments_tenant_report ON manual_report_attachments (tenant_id, manual_report_id);

-- Investigation plans. One per incident, potentially superseded on replan.
CREATE TABLE plans (
    id            UUID PRIMARY KEY,
    tenant_id     UUID NOT NULL REFERENCES tenants(id),
    incident_id   UUID NOT NULL REFERENCES incidents(id),
    steps         JSONB NOT NULL,  -- ordered list of investigation tasks
    superseded_by UUID REFERENCES plans(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_plans_tenant_incident ON plans (tenant_id, incident_id);

-- Evidence collected during investigation. Many per incident.
CREATE TABLE evidence (
    id            UUID PRIMARY KEY,
    tenant_id     UUID NOT NULL REFERENCES tenants(id),
    incident_id   UUID NOT NULL REFERENCES incidents(id),
    source        TEXT NOT NULL,   -- "kubernetes", "prometheus", "loki", ...
    tool_name     TEXT NOT NULL,   -- specific MCP tool call
    payload       JSONB NOT NULL,  -- raw evidence
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_evidence_tenant_incident ON evidence (tenant_id, incident_id);

-- Hypotheses: proposed root causes. Ranked by confidence.
CREATE TABLE hypotheses (
    id            UUID PRIMARY KEY,
    tenant_id     UUID NOT NULL REFERENCES tenants(id),
    incident_id   UUID NOT NULL REFERENCES incidents(id),
    description   TEXT NOT NULL,
    confidence    NUMERIC(3,2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    supporting_evidence UUID[] NOT NULL,  -- references evidence.id
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_hypotheses_tenant_incident ON hypotheses (tenant_id, incident_id);

-- Approval requests + decisions. In Phase 1, decision is captured from a CLI
-- prompt (see ADR 0005); the schema is agnostic to interface.
CREATE TABLE approvals (
    id              UUID PRIMARY KEY,
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    incident_id     UUID NOT NULL REFERENCES incidents(id),
    proposed_action JSONB NOT NULL,   -- structured action description
    reason          TEXT NOT NULL,
    expected_impact TEXT NOT NULL,
    risk_score      NUMERIC(3,2) NOT NULL CHECK (risk_score BETWEEN 0 AND 1),
    rollback_plan   TEXT NOT NULL,
    verification    TEXT NOT NULL,  -- SUPERSEDED: see Amendment (verification as structured checks) — JSONB from migration 0003
    requested_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at      TIMESTAMPTZ,
    decided_by      TEXT,             -- operator identifier
    decision        TEXT,             -- "approved" | "rejected" | NULL if pending
    decision_notes  TEXT
);
CREATE INDEX ix_approvals_tenant_incident ON approvals (tenant_id, incident_id);
CREATE INDEX ix_approvals_pending         ON approvals (tenant_id)
    WHERE decision IS NULL;

-- Remediations executed after approval.
CREATE TABLE remediations (
    id               UUID PRIMARY KEY,
    tenant_id        UUID NOT NULL REFERENCES tenants(id),
    incident_id      UUID NOT NULL REFERENCES incidents(id),
    approval_id      UUID NOT NULL REFERENCES approvals(id),
    action_type      TEXT NOT NULL,   -- e.g. "restart_pod", "scale_deployment"
    action_input     JSONB NOT NULL,
    action_output    JSONB,
    status           TEXT NOT NULL,   -- "pending" | "executing" | "succeeded" | "failed"
    started_at       TIMESTAMPTZ,
    completed_at     TIMESTAMPTZ,
    error_message    TEXT
);
CREATE INDEX ix_remediations_tenant_incident ON remediations (tenant_id, incident_id);

-- Verifications: did the remediation actually fix the incident?
CREATE TABLE verifications (
    id             UUID PRIMARY KEY,
    tenant_id      UUID NOT NULL REFERENCES tenants(id),
    incident_id    UUID NOT NULL REFERENCES incidents(id),
    remediation_id UUID NOT NULL REFERENCES remediations(id),
    outcome        TEXT NOT NULL,   -- "succeeded" | "failed" | "inconclusive"
    checks_run     JSONB NOT NULL,  -- list of verification tool calls + results
    verified_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- The events log / outbox. Every event from the catalog lands here in the
-- same transaction as its underlying state change.
CREATE TABLE events (
    id               BIGSERIAL PRIMARY KEY,
    tenant_id        UUID NOT NULL REFERENCES tenants(id),
    event_id         UUID NOT NULL UNIQUE,  -- stable UUID for the event itself
    event_type       TEXT NOT NULL,          -- "AlertReceived", "IncidentCreated", ...
    event_version    INTEGER NOT NULL,       -- schema version of this event type
    correlation_id   UUID NOT NULL,          -- incident.correlation_id
    aggregate_type   TEXT NOT NULL,          -- "incident", "plan", "approval", ...
    aggregate_id     UUID NOT NULL,
    payload          JSONB NOT NULL,
    metadata         JSONB NOT NULL DEFAULT '{}'::JSONB,  -- actor, trace_id, etc.
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at     TIMESTAMPTZ  -- NULL = not yet delivered by relay
);
CREATE INDEX ix_events_tenant_correlation ON events (tenant_id, correlation_id);
CREATE INDEX ix_events_unpublished         ON events (created_at)
    WHERE published_at IS NULL;
CREATE INDEX ix_events_aggregate           ON events (aggregate_type, aggregate_id);
```

Every table's PK is a UUID (not `SERIAL`) because UUIDs are safe to
generate before the DB round-trip — the LangGraph node knows an
incident's ID the moment it decides to create one, which is what makes
event correlation IDs work naturally. The `events` table itself uses
`BIGSERIAL` because it's an append-only log where insertion order matters
for the relay.

## Event catalog additions

The event catalog in the architecture doc listed `AlertReceived` as the
Phase 1 trigger. This ADR adds one peer event to make manual creation
first-class:

- `IncidentReportedManually` — carries the submitter, the full report
  form, and attachment references. Fires from the CLI (Phase 1) and
  dashboard (Phase 7). Peers with `AlertReceived`; both lead to
  `IncidentCreated` as the next event in the flow.

Both trigger events are terminal at the "trigger" stage: they capture
what happened outside the system. `IncidentCreated` (which follows either
one) is what the Supervisor agent listens for — the agent doesn't care
how the incident got created, only that one exists.

## Event envelope

All events share the same envelope shape, versioned from day one:

```json
{
  "event_id":       "UUID",
  "event_type":     "IncidentCreated",
  "event_version":  1,
  "tenant_id":      "UUID",
  "correlation_id": "UUID",
  "aggregate_type": "incident",
  "aggregate_id":   "UUID",
  "occurred_at":    "2026-08-03T12:34:56Z",
  "payload":        { "...event-type-specific fields..." },
  "metadata":       {
      "trace_id":   "OTel trace id",
      "actor":      "supervisor-agent" or "user:alice"
  }
}
```

`event_version` is not decorative — event schemas evolve. Handlers
dispatch on `(event_type, event_version)` so a v2 payload doesn't break a
v1 consumer, and vice versa. This is the boring version of forward
compatibility, and it's cheap to build in and expensive to add later.

## Outbox relay

> **This section describes the original all-or-nothing model. See
> *Amendment (delivery tracking)* below for the current per-subscriber
> model, which is what chunk 2 actually implements.** The reasoning
> here is retained because it explains *why* the per-subscriber model
> exists.

The relay is a background async task inside the same Python process as
the LangGraph runtime in Phase 1 (single-instance-per-tenant is fine).
The loop, roughly:

```python
async def relay_once():
    async with db.transaction():
        rows = await db.fetch("""
            SELECT id, event_type, payload, metadata
            FROM events
            WHERE published_at IS NULL
            ORDER BY id
            LIMIT 100
            FOR UPDATE SKIP LOCKED
        """)
        for row in rows:
            await dispatch(row)  # in-process pub/sub in Phase 1
            await db.execute(
                "UPDATE events SET published_at = NOW() WHERE id = $1",
                row["id"],
            )
```

`FOR UPDATE SKIP LOCKED` matters even for a single relay worker — it means
"if you crash mid-loop and restart, another instance can pick up
immediately without racing on the same row." In a broker-backed future
(Phase 8+), the same relay code just swaps `dispatch()` for a Kafka/NATS
producer.

**Idempotency.** Consumers key off `event_id` (unique across the whole
`events` table). Delivering an event twice — which can happen on a
crash-between-publish-and-mark — is not a bug at the consumer, it's the
expected at-least-once semantic; consumers dedupe.

## Consequences

**Positive.**
- The event log is the audit trail, so "produce the RCA report" and
  "let the Memory agent replay past incidents" are the same query in
  different projections. No separate audit infrastructure.
- `tenant_id` is free forever. The migration that would have cost us a
  week later is now a column and an index.
- Outbox pattern removes the dual-write race between database and message
  bus — a class of bug that's very hard to reason about and easy to
  reproduce in prod, and we don't have to.
- Every table is UUID-keyed, so we can generate IDs before hitting the
  DB. Simpler flow, no round-trip surprise.

**Negative / risks.**
- Extra tables to maintain, extra events to write. Fine; that's the
  domain.
- Outbox tables can grow unbounded without a cleanup job. Retention
  policy: keep everything for 90 days, then archive to S3 (this ties in
  cleanly with Phase 5's Documentation agent, which is already writing
  to S3). Cleanup job is a small piece of Phase 1 work, not deferred.
- Repository-layer `tenant_id` enforcement is a discipline, not a
  guarantee. RLS at the database is scheduled for the auth phase; until
  then, code review has to catch missing `tenant_id` filters. Test
  coverage for the repository layer is non-negotiable.

## Consequences for other components

- **LangGraph state graph.** Thread ID = `{tenant_id}:{incident_id}`.
  That's the pattern that keeps checkpointer state tenant-scoped from
  day one, at zero cost.
- **The Supervisor agent's entry point** subscribes to `IncidentCreated`,
  not to the trigger events. That decouples the agents from the trigger
  source — adding a third trigger later (e.g. PagerDuty, Slack `/incident`
  command) is a new event and a new emitter, not a change to any agent.
- **Phase 1 CLI (ADR 0005).** Dual-purpose from the start: approves
  pending remediations and creates manual incidents. Attachments are
  streamed to S3 via presigned upload URLs generated by the API layer;
  the CLI never touches AWS credentials.
- **Memory agent (Phase 4).** Episodic memory queries filter by
  `tenant_id`; vector memory (`pgvector`) collections are per-tenant.
  Manual reports' `description` text is indexed alongside RCA reports
  for similar-incident retrieval — a user's own words about past
  problems are exactly the corpus we want the semantic memory to hit on.
- **Dashboard (Phase 7).** Every API endpoint takes `tenant_id` from
  the authenticated user's JWT claims. The "report an incident" form
  in the dashboard is the same shape as the CLI command; both write to
  the same `manual_reports` table via the same API endpoint.

## Amendment (delivery tracking) — per-subscriber, dead-letter, retention

The original outbox section used a single `events.published_at` column,
which forced publishing to be all-or-nothing across every in-process
subscriber. That works for the walking skeleton but fails the moment
there are multiple subscribers with independent failure modes — Slack
rate-limits, PagerDuty's API blips, a memory-agent DB write times out.
An all-or-nothing model then forces a choice between (a) re-firing to
subscribers who already succeeded, or (b) blocking the event forever
until every subscriber recovers. Both are wrong.

### The new model

**Per-subscriber delivery tracking.** A separate table records one row
per `(event_id, subscriber)` pair, with its own attempts, backoff, and
dead-letter state. The relay dispatches per pair, not per event. One
slow or dead subscriber doesn't block another; retries are scoped to
the failing pair.

**`events.published_at` is retained as a derived convenience.** It's
updated to `NOW()` when every known subscriber row for that event has
`delivered_at IS NOT NULL`. Operators still get `WHERE published_at IS
NULL` as a "not fully delivered yet" grep, which is worth the small
maintenance cost.

**Dead-letter after N attempts.** No infinite retry loops. A
delivery row that hits `attempts >= 10` transitions to a terminal
`dead_lettered` state and is excluded from the poll query. Loud
structured logging (`event_id`, `subscriber`, `last_error`) so operators
notice. Manual re-queue via a CLI command lands as a small follow-on,
not chunk 2's responsibility.

**Backoff.** Exponential with jitter: `next_attempt_at = NOW() + min(60s
* 2^attempts, 1h)` plus ±20% jitter. Standard shape; no reason to
reinvent it.

**Retention/cleanup.** In-process daily task running in the same
FastAPI + LangGraph process, not a Kubernetes CronJob. Chunk 2's whole
point is that the events plumbing lives in one process (ADR 0006 §2);
adding a second process for a once-a-day query would be premature
operational complexity. Batch-archive events older than 90 days to
`s3://<bucket>/events-archive/{tenant_id}/{YYYY-MM}/{event_id}.jsonl`,
`DELETE` after successful S3 write, commit. Idempotent on restart —
if the process dies mid-archive, the next run picks up because
non-archived events are still in the table. Metrics: rows archived per
run, oldest remaining event age. When Phase 8+ moves to multi-instance,
this task migrates to a K8s CronJob or a leader-election-scoped task
— one line to move.

**Cadence/batch.** Poll every 1 second, batch of 100 pairs per loop.

### New table

Ships as `0002_event_deliveries.sql` alongside chunk 2's outbox code.
Chunk 1's `0001_phase1_core.sql` stays exactly what shipped — this is a
follow-on migration, not a rewrite of the first one.

```sql
CREATE TYPE event_delivery_status AS ENUM (
    'pending',       -- awaiting first attempt or next retry
    'delivered',     -- succeeded; delivered_at set
    'dead_lettered'  -- attempts >= 10, terminal, needs operator action
);

CREATE TABLE event_deliveries (
    event_id        UUID    NOT NULL REFERENCES events(event_id),
    subscriber      TEXT    NOT NULL,   -- e.g. "slack", "in-process:memory-agent"
    tenant_id       UUID    NOT NULL REFERENCES tenants(id),
    status          event_delivery_status NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at    TIMESTAMPTZ,
    last_error      TEXT,
    dead_lettered_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (event_id, subscriber)
);

-- Poll query hits this index. Partial-indexes only the rows the relay cares
-- about, which is a fraction of the table once most deliveries succeed.
CREATE INDEX ix_event_deliveries_pending ON event_deliveries (next_attempt_at)
    WHERE status = 'pending';

-- Grep for operator inspection of stuck / dead-lettered deliveries.
CREATE INDEX ix_event_deliveries_dead ON event_deliveries (tenant_id, subscriber, dead_lettered_at)
    WHERE status = 'dead_lettered';
```

### Revised relay loop

```python
async def relay_once():
    async with db.transaction():
        rows = await db.fetch("""
            SELECT ed.event_id, ed.subscriber, ed.attempts,
                   e.event_type, e.payload, e.metadata
              FROM event_deliveries ed
              JOIN events e ON e.event_id = ed.event_id
             WHERE ed.status = 'pending'
               AND ed.next_attempt_at <= NOW()
             ORDER BY ed.next_attempt_at
             LIMIT 100
               FOR UPDATE OF ed SKIP LOCKED
        """)

        for row in rows:
            try:
                await dispatch(row["subscriber"], row)
                await db.execute("""
                    UPDATE event_deliveries
                       SET status = 'delivered', delivered_at = NOW()
                     WHERE event_id = $1 AND subscriber = $2
                """, row["event_id"], row["subscriber"])
            except Exception as exc:
                attempts = row["attempts"] + 1
                if attempts >= 10:
                    await mark_dead_lettered(row, exc)
                else:
                    await schedule_retry(row, attempts, exc)

        # Best-effort: mark the parent event fully published when every
        # subscriber row for it is delivered. Not in the same statement
        # as above so a partial batch still makes progress.
        await db.execute("""
            UPDATE events e
               SET published_at = NOW()
             WHERE published_at IS NULL
               AND NOT EXISTS (
                   SELECT 1 FROM event_deliveries ed
                    WHERE ed.event_id = e.event_id
                      AND ed.status <> 'delivered'
               )
        """)
```

`FOR UPDATE OF ed SKIP LOCKED` narrows the lock to `event_deliveries`
(joining `events` for read only). Same crash-safety property as the
original design.

### How new subscribers get their delivery rows

Subscribers declare which `event_type` values they care about when they
register. When a new event is written to `events`, the outbox helper
inserts one `event_deliveries` row per subscriber whose declared
interest matches the event's type — **not** one row per registered
subscriber. All inserts happen in the same transaction as the event
itself, preserving the atomicity property that makes the outbox pattern
work.

```python
subscribers.register("slack", event_types={"ApprovalRequested"})
subscribers.register("in-process:memory-agent",
                     event_types={"IncidentClosed", "RCAGenerated"})

async def emit(event: Event, tx: Transaction) -> None:
    await tx.insert_event(event)
    for sub in subscribers.matching(event.event_type):
        await tx.insert_delivery(
            event_id=event.event_id,
            subscriber=sub.name,
            tenant_id=event.tenant_id,
        )
```

Declared interest, not fan-out-then-filter, because:

- The deliveries table grows only in proportion to actual subscribers,
  not in proportion to the cross-product of subscribers × events. This
  matters when Phase 5.5 lands PagerDuty, Jira, Statuspage, and Grafana
  webhook, most of which will care about a small subset of event types.
- `event_deliveries` becomes an honest record of "what each subscriber
  committed to consume." An operator's "why didn't Slack see this
  event?" question has one place to look: either there's a row (delivery
  failed or dead-lettered) or there isn't (subscriber didn't subscribe
  to this type).
- No wasted retry budget on events a subscriber was never going to
  process.

**A consequence to design tests for.** "No delivery row was inserted" is
a legitimate outcome, not a bug. Chunk 2's tests must cover both
directions:

- A subscriber declared for the event type gets a row.
- A subscriber not declared for the event type does not get a row.
- `events.published_at` is set on emit for events with zero matching
  subscribers — nobody cared, nothing to deliver, therefore fully
  published.

**Adding a subscriber later covers only events from registration
forward.** Historical backfill is a separate operator-triggered script,
not part of chunk 2. This matches the operational reality that a new
subscriber is a new consumer, not an historian.

### Idempotency contract unchanged

Consumers still dedupe on `event_id`. At-least-once delivery is still
the semantic. What changed: the relay no longer has to choose between
"replay to everyone" and "block forever" — it can now retry precisely
the pair that failed.

## Amendment (verification as structured checks) — chunk 4

The original `approvals.verification TEXT NOT NULL` column expressed
intent well enough for humans ("verify by checking the pod is Running")
but was wrong for machine execution. The verification node's contract
in `docs/phase-1/design.md §4.6` promises that "checks declared in the
approval are the checks the verification node runs; no others" — an
invariant that isn't enforceable when the field is free text, because
executing free text requires an LLM interpretation pass, which
reintroduces exactly the drift the invariant is meant to close.

### The new representation

`approvals.verification` becomes `JSONB` holding a structured list. Each
check names one MCP tool from the read-only Kubernetes client, concrete
arguments, and a structured assertion:

```json
{
  "checks": [
    {
      "tool": "pods_get",
      "args": {"namespace": "online-boutique", "name": "cartservice-xxx"},
      "assertion": {"path": "status.phase", "equals": "Running"}
    },
    {
      "tool": "pods_log",
      "args": {"namespace": "online-boutique", "name": "cartservice-xxx", "tail": 20},
      "assertion": {"path": "logs", "does_not_contain": "OOMKilled"}
    }
  ]
}
```

The verification node iterates the list, calls each named tool on
`k8s-mcp-readonly`, evaluates each assertion against the return value,
and writes one entry to `verifications.checks_run` per check with its
outcome. If every assertion passes → `VerificationSucceeded`; otherwise
`VerificationFailed`.

### Assertion vocabulary — Phase 1

Deliberately minimal. Six operators, no more:

| Operator | Semantics |
|---|---|
| `equals` | JSONPath-extracted value equals the given value |
| `not_equals` | JSONPath-extracted value does not equal |
| `contains` | Substring for strings; membership for arrays |
| `does_not_contain` | Inverse of `contains` |
| `greater_than` | Numeric comparison |
| `less_than` | Numeric comparison |
| `exists` | Path resolves to non-null |

Extending is adding one entry to the dispatch table. This is
deliberately not JSONLogic, not a proto-DSL — the boring answer.

### Migration

```sql
-- 0003_approvals_verification_jsonb.sql
ALTER TABLE approvals
    ALTER COLUMN verification TYPE JSONB USING to_jsonb(verification);
```

The `USING` clause wraps any pre-existing rows' text values as JSONB
strings so the migration is safe on a live table. Phase 1 has no such
rows yet (chunk 4 is what introduces the risk node that writes them),
but the safety belt costs nothing.

### Risk node responsibility

When the risk node produces the approval, it produces the verification
list in the structured shape above. The LLM is prompted to output the
structured list; a validation pass rejects malformed lists (missing
`tool`, missing `assertion`, unknown operator) and re-prompts once, then
errors — same pattern as the planner's ≤3-step rule from chunk 3.

### What doesn't change

- `approvals.rollback_plan` stays `TEXT`. The rollback plan is
  human-read in Phase 1 (an operator's fallback if the automatic
  remediation fails), not machine-executed. When rollback becomes
  automatic (Phase 3+ Critic agent territory), we'll revisit this.
- Every other column on `approvals`. Same shape.

## References

- Architecture doc §7 (Event Catalog) and §8 (Memory Architecture)
- ADR 0002 (EKS access entries — same principle: enforce at the boundary
  where enforcement is actually possible)
- [Chris Richardson: Transactional Outbox pattern](https://microservices.io/patterns/data/transactional-outbox.html)
- [SeatGeek engineering: Transactional Outbox in practice](https://chairnerd.seatgeek.com/transactional-outbox-pattern/)
