-- Phase 1 core schema — copied verbatim from ADR 0004 (docs/adr/0004).
-- This file is the authoritative DDL; sentinel/db/models.py mirrors it for
-- querying. The 0001_phase1_core Alembic revision executes this file in its
-- upgrade(); the downgrade() drops the same tables in reverse order.
--
-- Do NOT edit this to add columns/constraints discovered later (e.g. the
-- §10 alertmanager fingerprint, the §8 approvals.resumeable flag). Those are
-- a new ADR + a 0002_*.sql, per design §6.2.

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

-- Approval requests + decisions.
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

-- Seed the single Phase 1 tenant (design §6.3). Kept in sync with
-- sentinel.tenancy.DEFAULT_TENANT_ID.
INSERT INTO tenants (id, name)
VALUES ('00000000-0000-0000-0000-000000000001'::UUID, 'default')
ON CONFLICT DO NOTHING;
