-- Convert approvals.verification from TEXT to JSONB (ADR 0004 §Amendment
-- (verification as structured checks)). The USING clause wraps any existing
-- text rows as JSONB strings so the change is safe on a live table; Phase 1
-- has no such rows yet (chunk 4's risk node is what first writes them).

ALTER TABLE approvals
    ALTER COLUMN verification TYPE JSONB USING to_jsonb(verification);
