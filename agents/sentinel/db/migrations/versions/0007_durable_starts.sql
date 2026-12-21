ALTER TABLE incidents ADD COLUMN start_dispatch TEXT;
ALTER TABLE incidents ADD CONSTRAINT valid_start_dispatch
    CHECK (start_dispatch IS NULL OR start_dispatch IN ('queued', 'claimed'));
CREATE INDEX ix_incidents_queued_starts ON incidents (tenant_id, opened_at)
    WHERE start_dispatch = 'queued';
