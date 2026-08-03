# ADR 0004 — Incident data model in Postgres

**Status:** Accepted (Phase 1)
**Date:** 2026-08
**Amended:** 2026-08 — first-class manual incident creation added as a peer
of alert-triggered creation. Amendment made in-place because the ADR had
just been drafted and never committed; had it been merged, this would have
been a new ADR superseding it.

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
    verification    TEXT NOT NULL,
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

## References

- Architecture doc §7 (Event Catalog) and §8 (Memory Architecture)
- ADR 0002 (EKS access entries — same principle: enforce at the boundary
  where enforcement is actually possible)
- [Chris Richardson: Transactional Outbox pattern](https://microservices.io/patterns/data/transactional-outbox.html)
- [SeatGeek engineering: Transactional Outbox in practice](https://chairnerd.seatgeek.com/transactional-outbox-pattern/)
