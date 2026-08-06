-- Phase 1 outbox delivery tracking — from the ADR 0004 amendment
-- (per-subscriber delivery). Follow-on to 0001; 0001 is untouched.
--
-- One row per (event_id, subscriber) the outbox committed to deliver. The
-- relay drives each row independently: retry with backoff, or dead-letter
-- after too many attempts. The FK cascades on delete so the retention job
-- can archive+delete an aged event without a manual delivery-row cleanup.

CREATE TYPE event_delivery_status AS ENUM (
    'pending',       -- awaiting first attempt or next retry
    'delivered',     -- succeeded; delivered_at set
    'dead_lettered'  -- attempts >= 10, terminal, needs operator action
);

CREATE TABLE event_deliveries (
    event_id         UUID    NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    subscriber       TEXT    NOT NULL,   -- e.g. "slack", "in-process:memory-agent"
    tenant_id        UUID    NOT NULL REFERENCES tenants(id),
    status           event_delivery_status NOT NULL DEFAULT 'pending',
    attempts         INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at     TIMESTAMPTZ,
    last_error       TEXT,
    dead_lettered_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (event_id, subscriber)
);

-- The relay's poll query hits this partial index — only the rows it cares
-- about, a small fraction of the table once most deliveries succeed.
CREATE INDEX ix_event_deliveries_pending ON event_deliveries (next_attempt_at)
    WHERE status = 'pending';

-- Operator grep for stuck / dead-lettered deliveries.
CREATE INDEX ix_event_deliveries_dead ON event_deliveries (tenant_id, subscriber, dead_lettered_at)
    WHERE status = 'dead_lettered';
