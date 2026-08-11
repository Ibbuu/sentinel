# ADR 0007 — Ingestion idempotency and the resume-scan flag

**Status:** Accepted (Phase 1, chunk 5)
**Date:** 2026-08

## Context

Chunk 5 adds the ingesters (Alertmanager + manual) and the API startup
routine. Both need schema the ADR 0004 `0001` core schema deliberately did
not include, deferred under design §6.2 ("a discovered gap is a new ADR + a
new migration"):

1. **Ingestion idempotency (design §10).** Alertmanager re-sends a firing
   alert every scrape interval; a manual report can be double-submitted. The
   first webhook opens an incident, retries must attach to it rather than
   spawn duplicates. This needs a **fingerprint** on `incidents` and a dedup
   rule over it.
2. **Interrupted-thread resume (design §8).** On restart, `api/startup.py`
   scans the checkpointer for threads that were mid-interrupt, marks their
   approvals resumeable, and does *not* auto-resume. This needs a
   **`resumeable`** flag on `approvals`.

The design §10 sketch proposed a `(tenant_id, fingerprint, opened_within_hour)`
unique constraint and called it "enough for Phase 1." Pinning down the
details surfaced two problems with the obvious implementations — see Decision
2. This ADR supersedes that sketch and ships migration
`0004_dedup_and_resumeable.sql`.

## Decisions

### 1. How the fingerprint is computed (not Alertmanager's own)

The fingerprint is a SHA-256 hex digest of a canonical identity string,
stored in `incidents.fingerprint` (TEXT).

- **Alertmanager path:** hash over `alertname` + `namespace` + a
  **configurable** set of identity labels. We deliberately do **not** reuse
  Alertmanager's own `fingerprint` field — it is computed over the full
  label set including `startsAt`, so every re-send has a different value and
  dedup never fires. The identity labels are a config knob:

  `SENTINEL_ALERT_IDENTITY_LABELS`, default `["alertname", "namespace", "pod"]`.

  The digest is taken over those labels' values in a stable order, so the
  same logical alert always hashes the same regardless of label ordering or
  volatile fields.

- **Manual path:** hash over `description` + `suspected_service`. A double
  click on "submit" for the same report dedups; two genuinely different
  reports do not collide.

### 2. Dedup is a rolling window in the query, backed by a partial unique index

**Rolling, not bucketed** — a bucketed `date_trunc('hour', opened_at)` column
has off-by-one behavior at bucket boundaries (a re-send at 10:59 and 11:01
lands in different buckets and duplicates). A rolling "opened within the last
hour" window has no boundary artifact.

**But the window cannot live in the index predicate.** The natural
expression —

```sql
-- INVALID: Postgres rejects this
CREATE UNIQUE INDEX ix_incidents_dedup_active ON incidents (tenant_id, fingerprint)
    WHERE closed_at IS NULL AND opened_at > NOW() - INTERVAL '1 hour';
```

— fails at migration time with *"functions in index predicate must be marked
IMMUTABLE"*. `NOW()` / `CURRENT_TIMESTAMP` are `STABLE`, not `IMMUTABLE`, and
index predicates are evaluated at build time against a fixed definition; a
moving `NOW()` boundary is not a thing an index can represent.

So the responsibility splits, keeping the rolling semantics but putting each
half where it is valid:

- **Partial unique index (the race-safe backstop):**

  ```sql
  CREATE UNIQUE INDEX ix_incidents_dedup_active
      ON incidents (tenant_id, fingerprint)
      WHERE closed_at IS NULL;
  ```

  Immutable predicate. Enforces the invariant that matters: **at most one
  open incident per fingerprint per tenant.** A firing alert that re-sends
  while its incident is still open can never create a second incident, even
  under a race between two concurrent webhooks. (NULL fingerprints are
  distinct under a unique index, so pre-ingester or fingerprint-less rows are
  unaffected.)

- **Rolling 1-hour window (the ingester query):** before inserting, the
  ingester looks for a dedup target —

  ```sql
  SELECT id FROM incidents
   WHERE tenant_id = :tenant AND fingerprint = :fp
     AND (closed_at IS NULL OR opened_at > NOW() - INTERVAL '1 hour')
   ORDER BY opened_at DESC
   LIMIT 1;
  ```

  `NOW()` is fine here — it is a plain query, not an index predicate. A hit
  means "same alert, still active or re-firing within an hour of opening" →
  **dedup**: return the existing `incident_id`, do not start a second graph
  run, emit nothing new. A miss → `INSERT ... ON CONFLICT (tenant_id,
  fingerprint) WHERE closed_at IS NULL DO NOTHING` (the index backstops the
  select→insert race), then start the run.

This covers both cases the design cares about: storm/re-send while open
(index + open-arm of the query) and flapping re-fire shortly after close
(the `opened_at > NOW() - 1h` arm). Smarter correlation (grouping related but
non-identical alerts) stays a Phase 5.5 concern, exactly as design §10 says.

### 3. `approvals.resumeable` flag for the startup scan

`approvals.resumeable BOOLEAN NOT NULL DEFAULT FALSE`. Per design §8, on
FastAPI startup `api/startup.py` scans the checkpointer for threads that were
mid-interrupt when the process died, logs a warning for each, and sets
`resumeable = TRUE` on the pending approval. It never auto-resumes — a stale
approval executing a remediation against a cluster that has moved on is
exactly the failure this guards against. The CLI surfaces these as
`[resumeable]` in `sentinel approvals pending`; the operator decides. Default
`FALSE` is correct for every normally-created approval and safe for existing
rows.

## Migration — `0004_dedup_and_resumeable.sql`

```sql
ALTER TABLE incidents ADD COLUMN fingerprint TEXT;

CREATE UNIQUE INDEX ix_incidents_dedup_active
    ON incidents (tenant_id, fingerprint)
    WHERE closed_at IS NULL;

ALTER TABLE approvals ADD COLUMN resumeable BOOLEAN NOT NULL DEFAULT FALSE;
```

`fingerprint` is nullable (safe to add to a live table with existing rows;
the ingesters always populate it going forward). Revision id
`0004_dedup_and_resumeable` (25 chars) stays under Alembic's `VARCHAR(32)`
`version_num` limit — see the length trap that reddened chunk 4's first CI
run. Downgrade drops the index and both columns.

## Consequences

**Positive.**
- Dedup semantics are honest: the invariant ("one open incident per
  fingerprint") is enforced by the database and cannot be raced past; the
  time window is explicit and rolling, with no bucket-boundary surprises.
- The fingerprint inputs are configurable per deployment
  (`SENTINEL_ALERT_IDENTITY_LABELS`) without a code change.
- `resumeable` makes the §8 startup story real without auto-resuming.

**Negative / risks.**
- The recently-closed-refire arm (`opened_at > NOW() - 1h` with the prior
  incident *closed*) is advisory — enforced in the query, not by a
  constraint. Two simultaneous webhooks could both miss the select and both
  insert. This does **not** produce duplicate *open* incidents: each insert
  creates a new open row, and the partial unique index + `ON CONFLICT DO
  NOTHING` collapse the second. The residual is only that a re-fire landing
  in the exact select→insert race window is treated as a fresh incident
  rather than attached to the just-closed one — an acceptable degradation for
  Phase 1, not a duplicate.
- A fingerprint over a fixed label set can under-dedup if an operator's
  alerts don't carry `pod` (then two pods' alerts dedup together). Mitigated
  by the config knob; documented for Phase 5.5's smarter correlation.

## References

- Design §8 (startup routine — interrupted-threads resume), §10 (production
  concerns — ingestion idempotency).
- ADR 0004 (incident data model — the `0001` schema this amends) and ADR
  0006 (interrupt mechanics — what `resumeable` protects).
- PostgreSQL: index predicates and expressions must be `IMMUTABLE`
  (`CREATE INDEX` docs).
