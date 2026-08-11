-- Ingestion idempotency + resume-scan flag (ADR 0007).
--
-- incidents.fingerprint: SHA-256 identity digest the ingesters compute
-- (nullable so this is safe on a live table; ingesters always populate it).
--
-- ix_incidents_dedup_active: at most one OPEN incident per (tenant,
-- fingerprint). The predicate is IMMUTABLE (no NOW()) on purpose — the
-- rolling 1-hour window lives in the ingester's dedup query, not here. See
-- ADR 0007 §Decision 2.
--
-- approvals.resumeable: set TRUE by the startup interrupted-thread scan
-- (design §8); never auto-resumed.

ALTER TABLE incidents ADD COLUMN fingerprint TEXT;

CREATE UNIQUE INDEX ix_incidents_dedup_active
    ON incidents (tenant_id, fingerprint)
    WHERE closed_at IS NULL;

ALTER TABLE approvals ADD COLUMN resumeable BOOLEAN NOT NULL DEFAULT FALSE;
