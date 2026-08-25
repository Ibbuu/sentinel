# ADR 0017 — Authentication, operator RBAC, tenancy enforcement

**Status:** Accepted
**Date:** 2026-08
**Deciders:** product owner
**Consulted:** chat (design partner), Claude Code (code-grounded ground truth)
**Depends on:** ADR 0015 (SHIC), ADR 0016 (mid-market)
**Revised:** 2026-08 (during review) — fixed the RLS bypass claim (FORCE
ROW LEVEL SECURITY required; table-owner bypass is a real hole the
original decision missed) and switched the P0a auth transport to Bearer
tokens rather than session cookies (P0a has no browser; only the CLI). See
"Revisions during review" section below.
**Ratified:** 2026-08 (post-P0a-chunk-1 implementation) — §5 policy
snippet now includes `WITH CHECK` (not just `USING`), and §6 test
strategy documented as structural-per-table + functional-on-`incidents`
rather than full-functional-per-table. Both amendments record the code
as shipped; see "Ratifications post-P0a-chunk-1 implementation" section
below.

## Context

With deployment model (SHIC) and segment (mid-market) decided, P0a's auth
and tenancy design becomes concrete. This ADR specifies:

1. The OIDC integration for operator authentication.
2. The operator RBAC role model.
3. How the webhook (Alertmanager, PagerDuty) authenticates in the absence
   of a human.
4. Tenant resolution flow.
5. Postgres row-level security as defense-in-depth.
6. The RLS test tier that gates every PR touching tenant-scoped tables.

Code-grounded starting state: `agents/sentinel/api/dependencies.py::operator()`
returns the `X-Sentinel-Operator` header unchecked. Webhook auth is a
shared bearer token per ADR 0008 (retained; see §3 below).
`TenantScopedRepository` already scopes queries; only tenant resolution
changes.

## Decisions

### 1. OIDC via a small set of pluggable providers; Bearer tokens for the CLI

**Providers.** Support **Google, Okta, Azure AD, and a generic OIDC
provider** (issuer URL + client ID + client secret in Helm values).
Chosen because they cover >95% of mid-market IdPs.

**Not SAML in P0a.** SAML is enterprise stretch — added when an enterprise
customer requires it.

**Not username/password.** No local user database. If the customer's IdP is
down, Sentinel logins are down. That is a correct dependency; running a
shadow auth system is worse.

**Library:** `authlib` for the OIDC flow, per its wide adoption and
FastAPI integration.

**Primary transport in P0a: Bearer tokens, not session cookies.**

Rationale: P0a has no browser client. The only operator client is the
`sentinel` CLI (per ADR 0006 §3 — CLI is the P0a operator surface, the
dashboard lands in P5). A session cookie doesn't serve a CLI. Cookies were
in the initial draft of this ADR because a dashboard was implicit in the
author's assumptions; that was wrong for P0a.

**CLI login flow:**

- `sentinel login` invokes the OIDC provider using the **authorization
  code flow with PKCE via a short-lived localhost callback** (bind to
  `127.0.0.1:<random-port>`, receive the code, exchange for tokens, shut
  down the listener). Standard pattern; works for every OIDC provider we
  support without provider-specific device-code capability requirements.
- Fallback: if the environment can't open a browser (headless SSH,
  container), fall back to the OIDC **device authorization grant**
  (RFC 8628) — user visits a URL and enters a code. Providers that
  don't support device grant (Azure AD supports it, Okta supports it,
  Google supports it, generic-OIDC-provider-YMMV) fall back to a
  copy-paste code flow.
- Tokens (access token + refresh token) stored in
  `~/.config/sentinel/tokens.json`, mode `0600`. Access token sent as
  `Authorization: Bearer <token>` on every API call.
- Refresh handled transparently by the CLI before expiry.
- `sentinel logout` deletes the token file and revokes the refresh token
  at the provider (best-effort; missing revocation endpoint is not fatal).

**API token validation:**

- FastAPI dependency validates the Bearer token on every request:
  signature check against the provider's JWKS (cached, refreshed on
  key rotation), `aud`/`iss` claims match this deployment, `exp` is in
  the future.
- The `operator` FastAPI dependency (currently a header stub) becomes a
  real function returning an authenticated principal (subject, email,
  groups, role) derived from the validated token's claims.

**Later — when the P5 dashboard lands** — we add session cookies as an
alternative transport for browser clients. The token store on the server
side is unchanged; the cookie carries the same Bearer semantics. Not a
rewrite; a small addition when the browser client exists. Do not build
it now.

### 2. Operator RBAC — three roles, deployment-scoped

Since SHIC means one deployment = one tenant, RBAC is deployment-scoped.
Three roles:

- **`viewer`** — read incidents, evidence, approvals, RCAs. Cannot decide
  on approvals. Cannot configure. Cannot report incidents.
- **`operator`** — everything `viewer` can, plus decide on approvals
  (approve/reject) and manually report incidents via
  `sentinel incidents report`. This is the default role for on-call
  engineers.
- **`admin`** — everything `operator` can, plus modify Sentinel
  configuration (which integrations are enabled, alerting rules, etc.).
  Small user group.

**Role assignment:** derived from an OIDC group claim
(customer-configured in Helm values, e.g. `sentinelOperatorGroups:
[platform-oncall]`). No role management UI in P0a — role changes happen
in the customer's IdP.

**Not more granular than three roles in P0a.** Resource-scoped RBAC
("this operator can only approve for namespace X") is enterprise-stretch.
Deferred.

### 3. Webhook authentication stays as-is (per ADR 0008), extended for tenant identification

ADR 0008 established a shared bearer token for the Alertmanager webhook.
Under SHIC, that's fine — one deployment, one tenant, one shared secret.
No change.

**One addition:** the webhook can be configured with a `sourceIdentifier`
in Helm values (e.g. `"prod-alertmanager"`, `"staging-alertmanager"`).
This gets recorded on the incident as `alert_source` for audit clarity.
No new authentication mechanism; just better labeling.

### 4. Tenant resolution — deployment-scoped, no principal→tenant mapping

**Since SHIC means one deployment = one tenant, tenant resolution is
trivial: the tenant ID is a Helm value baked into the runtime
configuration.** No per-request tenant lookup, no user→tenant table.

Concretely:

- `Settings.tenant_id` is populated from `SENTINEL_TENANT_ID` environment
  variable (set by Helm from `tenantId` value).
- `Settings.tenant_name` from `SENTINEL_TENANT_NAME` (human-readable,
  used in UI/logs).
- `TenantScopedRepository(session, settings.tenant_id)` becomes the
  default construction; the seam that already exists continues to work.
- `TenantScopedRepository` starts to also issue `SET LOCAL
  app.tenant_id = <uuid>` inside the transaction whose queries it will
  scope (see decision 5 below). This is what wires the app-layer
  scoping to the DB-layer RLS enforcement.

**Transaction-scope requirement (implementer note).** `SET LOCAL` is
transaction-scoped in Postgres — it applies only inside the transaction
in which it was issued and is reset on `COMMIT`/`ROLLBACK`. The
repository must therefore guarantee an open transaction when it sets
`app.tenant_id`, on every use. The current code lets callers manage
`session.begin()` themselves; the repository's contract must change to
either open a transaction on entry, or refuse to operate outside one.
Refusing (raise a clear error if entered outside a transaction) is
easier to reason about and preferred; but "open one if none is active"
is acceptable if it plays nicely with existing `async with
session.begin()` blocks the callers already use.

**A small forward-looking note.** If ADR 0015 is ever revisited and SAIC
is added as a second product, this changes: tenant resolution becomes
per-request, derived from the authenticated principal's OIDC claims. The
`TenantScopedRepository` seam absorbs that change well — only the
tenant-resolution wiring in `api/dependencies.py` needs rewriting. Named
so we don't accidentally over-generalize now.

### 5. Postgres row-level security as defense-in-depth (with FORCE RLS)

Even under SHIC (single tenant per deployment), enable RLS. Reasoning:

- **Defense in depth.** App-code has bugs. RLS catches "we forgot to
  filter by tenant in this new query" at the database layer, before
  customer data leaks.
- **Future-proof for SAIC.** If we ever run multi-tenant, RLS is already
  there.
- **Compliance evidence.** SOC2 auditors love "isolation enforced at the
  database, not just the application."

**Enforcement caveat that was missed in the initial draft and is now
central to the design.** In Postgres, two roles bypass RLS by default:
the superuser (obvious) *and the table owner* (less obvious). Sentinel's
DB role runs Alembic migrations, which means it owns every table it
creates, which means without explicit hardening every `tenant_isolation`
policy would be silently inert on the app's own connections — the entire
defense would be void.

**The fix: `FORCE ROW LEVEL SECURITY` on every tenant-scoped table.**
This makes RLS apply even to the table owner, closing the ownership
bypass. Ownership-independent, simpler than splitting into
migration-owner and app-user roles, and works for a single DB user in the
Helm chart values.

**Implementation:**

```sql
-- migration 0006_rls.sql (P0a)

-- Enable RLS.
ALTER TABLE incidents ENABLE ROW LEVEL SECURITY;
ALTER TABLE plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence ENABLE ROW LEVEL SECURITY;
-- ... every tenant-scoped table

-- Force RLS to apply to the table owner as well as ordinary roles.
-- Without this, Sentinel's DB role (which runs migrations and owns the
-- tables) would silently bypass every policy below.
ALTER TABLE incidents FORCE ROW LEVEL SECURITY;
ALTER TABLE plans FORCE ROW LEVEL SECURITY;
ALTER TABLE evidence FORCE ROW LEVEL SECURITY;
-- ... every tenant-scoped table

-- Policies. Uses one-arg current_setting(): missing app.tenant_id
-- errors deliberately (see fail-closed note below), rather than the
-- soft two-arg current_setting('app.tenant_id', true) which would
-- return NULL and silently mask misuse.
--
-- Both USING (read filter) and WITH CHECK (write filter) are set to the
-- same predicate. USING alone would only block cross-tenant reads; it
-- would silently allow a session scoped to tenant A to INSERT or UPDATE
-- rows with tenant_id = B. WITH CHECK closes that hole.
CREATE POLICY tenant_isolation ON incidents
    USING (tenant_id = current_setting('app.tenant_id')::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid);
CREATE POLICY tenant_isolation ON plans
    USING (tenant_id = current_setting('app.tenant_id')::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid);
-- ... every tenant-scoped table
```

**Fail-closed behavior of missing `app.tenant_id`.** `current_setting()`
without the two-arg soft form raises `unrecognized configuration
parameter` when the setting is unset. That is deliberate: an unset
`app.tenant_id` means the calling code forgot to open the repository's
tenant-scoping path, which is a bug we want to fail loudly on rather
than silently returning zero rows or leaking cross-tenant data. Any
query issued through a session that did not go through
`TenantScopedRepository` will error at the database.

**Superuser is separately excluded.** The DB user Sentinel uses is not a
superuser. Superusers bypass RLS regardless of FORCE — but a non-superuser
role plus FORCE RLS closes both bypass paths.

**Migration ordering:** RLS enable + FORCE + policies land as a single
migration after all tables exist. Since Phase 1 shipped 0001-0004 already
and 0005 is retired (reverted interim episodic memory), this is migration
0006. **Implementer: verify with `ls agents/sentinel/db/migrations/versions/`
before generating the revision — if 0006 was claimed by another change
between this ADR being written and its implementation, use the next
available number.**

### 6. RLS test suite — mandatory, gates every PR

RLS without a test that proves isolation is theater.

**Test tier:** new `agents/tests/rls/` directory. Real Postgres
(testcontainers). Two shapes, both required:

- **Structural (per-table).** Enumerates every tenant-scoped table via
  a maintained list; for each, asserts RLS is ENABLED, FORCE RLS is
  set, and a `tenant_isolation` policy is present. A tenant-scoped
  table added without wiring RLS fails CI at collection time, not as a
  missing-coverage line. This is what covers "every table" for the
  isolation invariant.
- **Functional (on `incidents` only, since every tenant-scoped table
  shares the identical policy shape).** Cross-tenant read isolation
  (a session scoped to tenant A cannot see tenant B rows); WITH CHECK
  write isolation (cannot INSERT or UPDATE a row for a foreign tenant
  even when the session is scoped correctly); fail-closed on missing
  `app.tenant_id` (any query outside `TenantScopedRepository` errors
  rather than silently returning zero rows).

**Why structural-per-table plus functional-on-one, rather than
full-functional-per-table.** Every tenant-scoped table shares the
identical policy shape (`USING` + `WITH CHECK` on
`tenant_id = current_setting('app.tenant_id')::uuid`), so a functional
test on any one of them is a functional test of the shape. Duplicating
the functional test across every table adds runtime and maintenance
cost without adding coverage of a new failure mode. The structural
check catches the failure mode that would matter — a new table forgets
to enable the shape at all — and does it more reliably than
per-table functional tests would.

**One test per tenant-scoped table for the structural check. No
exceptions.** If a new table is added without an accompanying
structural entry, CI fails.

**Also test the FORCE RLS behavior specifically.** A test that connects
as the table-owner role, sets `app.tenant_id` to tenant A, and confirms
it still cannot see tenant B rows. Without this test, a future Postgres
version quirk or a migration that drops FORCE could silently regress
isolation without failing any other test.

## Consequences

**Positive:**
- Auth is real, not stub. `X-Sentinel-Operator` header is deleted.
- CLI auth flow is honest for the P0a-through-P4 operator experience.
- Tenant resolution works from a Helm-config source of truth.
- RLS provides defense-in-depth that actually applies to Sentinel's own
  connection, not just theoretical connections that would never exist.
- Missing tenant scoping fails loudly, not silently.
- Future SAIC pivot is bounded: only tenant-resolution wiring changes.
- Future dashboard is a small addition (cookie transport for the same
  token store), not a rewrite.
- Small, focused P0a scope — auth + RBAC + RLS + tests, no credential
  vault to build.

**Negative / risks:**
- CLI token storage in `~/.config/sentinel/tokens.json` is a real
  responsibility. File mode `0600` and clear docs on where the file
  lives; no encryption at rest for the token (that's a Bring-Your-Own-
  Keychain feature to add if operators ask). This is standard for
  developer CLIs; not novel.
- Localhost-callback OIDC flow requires the CLI to bind a random
  loopback port briefly. Firewalls that block loopback are rare but
  exist; the device-grant fallback covers that.
- Postgres `current_setting()` raising when unset means any code path
  that touches the DB without going through `TenantScopedRepository`
  breaks. That's the point, but it will surface as a first-week bug
  during P0a integration. Explicit test coverage on
  `TenantScopedRepository` entry/exit invariants is required.
- If the customer's IdP is misconfigured (wrong group claim name, wrong
  scopes), first-run debugging is painful. Mitigation: a `sentinel
  doctor` CLI command that validates OIDC config against the running
  deployment. Ships in P0a.

## Scope P0a — revised

Given ADR 0015 + 0016 + this ADR's revisions, the P0a scope from
`docs/product-roadmap.md` needs updating. What actually ships in P0a:

1. OIDC integration server-side (Google, Okta, Azure AD, generic) via
   authlib — token validation, JWKS caching, principal extraction.
2. **CLI login flow** (`sentinel login`, `sentinel logout`,
   `sentinel whoami`) with localhost-callback authorization-code + PKCE,
   device-grant fallback, token storage in `~/.config/sentinel/`.
3. Bearer-token authentication dependency for FastAPI, replacing the
   `X-Sentinel-Operator` stub.
4. Three-role operator RBAC (viewer, operator, admin) via OIDC group
   claims.
5. Tenant configuration via Helm values (`tenantId`, `tenantName`) →
   `Settings` → `TenantScopedRepository`.
6. `TenantScopedRepository` transaction contract change: guarantees an
   open transaction, issues `SET LOCAL app.tenant_id` inside it.
7. RLS policies + FORCE RLS on every tenant-scoped table (migration
   0006).
8. RLS test tier — one test per table minimum, plus explicit FORCE RLS
   coverage test.
9. `sentinel doctor` CLI command for OIDC config validation.
10. Webhook `sourceIdentifier` labeling (small addition to ADR 0008
    flow).
11. Documentation: how to configure OIDC in the Helm chart, how to map
    IdP groups to Sentinel roles, how the CLI auth flow works and where
    tokens live.

**Cut from the original P0a scope** (per ADR 0015):
- Per-tenant cluster credential vaulting (dissolved under SHIC).
- Per-tenant secret scoping in AWS Secrets Manager (dissolved).

**Moved from P0a to P0b:**
- Per-tenant LLM cost accounting. This is governance, not safety-floor.
  Belongs with LLM cost/rate governance in P0b.

**Duration estimate revised:** 6-9 weeks (down from 8-12), given SHIC
dissolves the credential-vault work.

## Revisions during review

The initial draft of this ADR had two errors that would have caused real
production problems:

1. **The RLS defense-in-depth was silently inert.** The original Decision 5
   only guarded against superuser bypass. Table-owner bypass was ignored;
   Sentinel's DB role owns every table (Alembic-created), which means the
   policies would have applied to no connection Sentinel ever uses. The
   fix (`FORCE ROW LEVEL SECURITY` on every tenant-scoped table) is now in
   the migration snippet. The §6 test tier would eventually have caught
   this in the "FORCE RLS specifically" test — the revision is that this
   test is now explicitly named rather than emergent.
2. **The auth transport (session cookie) didn't fit the P0a client (CLI).**
   The initial draft imported dashboard assumptions from later phases into
   P0a. The revision: Bearer tokens as the P0a primary, matching the CLI
   reality; cookies added later as an alternative transport when the P5
   dashboard exists.

Both fixes are folded into the decisions above. The "session cookie vs.
Bearer" sub-decision from the original ADR's "Open sub-decisions" section
is now resolved (Bearer, primary; cookies later, alternative). Other
sub-decisions from that section (authlib, three roles) stand.

**Session lifetime under Bearer tokens.** Access tokens: 1 hour lifetime
(typical OIDC default). Refresh tokens: 30 days absolute, single-use
rotation. The "12h idle / 30d absolute" from the original ADR was
cookie-shaped thinking; token-shaped thinking is "short-lived access,
refresh-with-rotation."

## Ratifications post-P0a-chunk-1 implementation

Two implementation choices deviated slightly from the accepted ADR;
both are stricter/safer than the original, so the ADR is amended
here to match the code rather than the code amended to match the ADR:

3. **§5 policy uses `WITH CHECK`, not just `USING`.** The original SQL
   snippet showed `USING` only, which would filter *reads* to the
   current tenant but not filter *writes* — a session scoped to tenant
   A could still INSERT or UPDATE a row with `tenant_id = B`. The
   implemented migration uses both `USING` and `WITH CHECK` with the
   same predicate, closing that hole. The snippet in §5 has been
   updated to match, with a comment explaining why.
4. **§6 RLS tests are structural-per-table + functional-on-`incidents`,
   not full-functional-per-table.** The original text said "one test
   per tenant-scoped table" and read as requiring the full functional
   flow (create tenant, populate, scope session, attempt cross-tenant
   access) for each table. Because every tenant-scoped table shares the
   identical policy shape, duplicating the functional flow across
   tables adds runtime and maintenance cost without covering a new
   failure mode. The implementation does structural checks (RLS
   ENABLED, FORCE set, policy present) for every table — which catches
   the failure mode that would matter (a new table forgets to wire
   RLS) — plus the full functional flow on `incidents` as the
   canonical proof-of-shape. Text in §6 has been updated to reflect
   this.

## References

- ADR 0006 (approval interrupt mechanics — establishes CLI as the P0a
  operator surface)
- ADR 0008 (alert webhook auth — retained)
- ADR 0015 (SHIC deployment model)
- ADR 0016 (mid-market segment)
- Code-grounded references: `agents/sentinel/api/dependencies.py`,
  `agents/sentinel/db/repository.py`, `agents/sentinel/tenancy.py`
- Postgres RLS docs: https://www.postgresql.org/docs/current/ddl-rowsecurity.html
  (see `FORCE ROW LEVEL SECURITY` in the `ALTER TABLE` reference for the
  table-owner bypass mechanics)
- Postgres `current_setting()` docs: https://www.postgresql.org/docs/current/functions-admin.html
  (behavior when the setting is unset)
- authlib OIDC integration: https://docs.authlib.org/en/latest/client/fastapi.html
- OAuth 2.0 Device Authorization Grant: https://datatracker.ietf.org/doc/html/rfc8628
- OAuth 2.0 for Native Apps (localhost redirect): https://datatracker.ietf.org/doc/html/rfc8252
