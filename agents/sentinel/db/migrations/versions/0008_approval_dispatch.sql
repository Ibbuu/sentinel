ALTER TABLE approvals ADD COLUMN decision_request JSONB;
ALTER TABLE approvals ADD COLUMN decision_submitted_at TIMESTAMPTZ;
ALTER TABLE approvals ADD COLUMN resume_dispatch TEXT;
ALTER TABLE approvals ADD COLUMN resume_confirmed_by TEXT;
ALTER TABLE approvals ADD COLUMN resume_confirmation TEXT;
ALTER TABLE approvals ADD COLUMN resume_confirmed_at TIMESTAMPTZ;
ALTER TABLE approvals ADD CONSTRAINT valid_approval_resume_dispatch CHECK (
    (decision_request IS NULL AND decision_submitted_at IS NULL AND resume_dispatch IS NULL)
    OR (decision_request IS NOT NULL AND decision_submitted_at IS NOT NULL
        AND resume_dispatch IS NOT NULL
        AND resume_dispatch IN ('queued', 'review', 'claimed'))
);
CREATE INDEX ix_approvals_queued_resumes ON approvals (tenant_id, requested_at)
    WHERE resume_dispatch = 'queued' AND decision IS NULL;
