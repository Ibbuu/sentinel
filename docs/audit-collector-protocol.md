# Experimental audit collector protocol, version 1

**Status: runtime implementation with deployed validation pending.** The opt-in runtime
can initialize an explicitly pre-enrolled stream, reconcile a collector head,
record operational events transactionally, dispatch checkpoints and enforce
the 60-second backlog check. Production collector deployment, independent
retention, complete action-coverage review and deployed recovery remain open.
The in-memory reference is not an independent audit anchor.

## Request and acknowledgement

The client sends `POST` to the operator-configured HTTPS endpoint. It sends a
`Bearer` credential in the Authorization header and a JSON object:

```json
{
  "version": 1,
  "tenant_id": "00000000-0000-0000-0000-000000000001",
  "stream_id": "00000000-0000-0000-0000-000000000002",
  "sequence": 1,
  "digest": "1111111111111111111111111111111111111111111111111111111111111111",
  "previous_digest": "0000000000000000000000000000000000000000000000000000000000000000"
}
```

Version is the integer 1; identifiers are UUIDs; sequence is an integer from
1 through 9223372036854775807; digests are 64 lowercase hexadecimal
characters. The first checkpoint has sequence 1 and a zero previous digest.
These are stream checkpoints, not the audit records themselves. The offline
record format below defines the digest and the runtime can persist it when
an audit stream is explicitly enabled.

Only HTTP 200 with JSON `{"accepted": <the complete checkpoint>}` acknowledges
delivery. The acknowledgement must match every field; missing, additional,
malformed or mismatched fields are rejected. The client refuses redirects,
does not inherit proxy settings, limits the response to 4096 bytes, and does
not automatically retry. Every network, status, or response validation
failure is reported to the caller. The isolated dispatcher retries the same
checkpoint after an uncertain result when invoked again; it is not scheduled.

## Experimental collector head read

The client sends `GET` to the same endpoint, with `Cache-Control: no-store`
and an `X-Sentinel-Audit-Nonce` header containing a fresh 32-character
lowercase hexadecimal nonce. The collector authenticates the credential,
looks up the tenant's previously enrolled stream, and returns HTTP 200:

```json
{
  "version": 1,
  "tenant_id": "00000000-0000-0000-0000-000000000001",
  "stream_id": "00000000-0000-0000-0000-000000000002",
  "nonce": "0123456789abcdef0123456789abcdef",
  "head": null
}
```

`head` is null only when that enrolled stream has never accepted a checkpoint;
otherwise it is the complete latest accepted checkpoint. The collector must
read its authoritative durable state, serialize the read with checkpoint
acceptance, echo the nonce exactly, set `Cache-Control: no-store`, and reject
unknown or unauthorized enrollment rather than treating it as empty. The
client verifies the nonce, expected tenant and stream, and any nested checkpoint
identity; invalid, missing, oversized, redirected, or unsuccessful responses
fail closed. The nonce detects replay of a previously captured response; it
does not prove an untrusted collector returned its current or durable state.
The volatile test double supports explicit in-memory enrollment only; its state
and credentials are not production-safe. Enrollment and reset APIs and
procedures are not defined by this read contract.

## Collector obligations

- Authenticate the request and authorize the credential for the tenant; do
  not use a shared credential to permit arbitrary tenant impersonation.
- Bind the tenant to an enrolled stream. Do not silently allow a new stream
  after reset, restore, or failover; an independently authorized, audited
  recovery procedure must be designed separately.
- Serialize competing requests for a tenant. Accept the first checkpoint only
  at sequence 1 with the zero previous digest. Accept a new checkpoint only
  at the next sequence and with the preceding accepted digest.
- Accept exact duplicates idempotently and return the same acknowledgement,
  including after a lost response. Reject conflicts, gaps, and stream forks.
- Persist accepted checkpoints durably and independently before acknowledging
  them. Restrict modification and deletion, use independently administered
  access, and retain them according to a separately agreed policy.

The test double implements enrollment, ordering, duplicate and conflict behavior
only in memory; it does not demonstrate durability, independent administration,
production authentication, retention, or safe disaster recovery. Checkpoint
acknowledgements alone do not prove the collector is honestly retaining data.

## Experimental record format

The version 1 record contains version, tenant and stream UUIDs, sequence,
previous digest, and an action containing an event UUID, action identifier,
actor identity, resource type and UUID, optional incident UUID, outcome, and
timezone-aware occurrence time normalized to UTC. The schema has no generic
payload field: raw prompts, responses, notes, attachment contents and secret
values must not be put into audit action metadata. Actor identities are
potentially personal data and require access controls.

Canonical bytes are the record's JSON representation with lexicographically
sorted keys, no insignificant whitespace, ASCII escaping for non-ASCII
characters, explicit null for absent incident IDs, and UTC timestamps as
emitted by the version 1 implementation. The digest is SHA-256 over the ASCII
domain `sentinel.audit.record.v1`, one zero byte, and those canonical bytes.
An executable fixed test vector is in `agents/sentinel/tests/unit/test_audit_record.py`.
Changing serialization requires a new version, not a silent change to this
format. A future persistent ledger must store enough information to reproduce
the exact bytes across software upgrades.

The offline verifier checks a complete stream from sequence 1 and can compare
it to an independently obtained checkpoint. It reports the number of records
after the checkpoint as unanchored. A self-consistent stream without a trusted
checkpoint does not prove that records were not rewritten or truncated.
Verification cannot prove that every relevant action was recorded.

The chosen initial retention policy is no automatic deletion of audit records;
protected archival, capacity management and any eventual deletion process
remain to be designed. Existing operational event-retention rules are unchanged.

## Local storage prototype

Migration `0015_audit_ledger` adds tenant-isolated streams and records with
forced RLS. A caller must explicitly initialize a stream with a stable UUID,
then append within the same tenant-scoped transaction as its domain change.
A per-tenant row lock serializes concurrent appenders. Exact event-ID retries
are idempotent and conflicting retries fail; canonical bytes are stored
alongside the digest, so verification does not depend on reserializing JSONB.
The complete-stream reader checks canonical bytes, identities, digest chain,
and head. The appender checks the current head, not the entire earlier history.

These APIs are connected to the opt-in production runtime. Sentinel does not
automatically create or enroll a stream; startup requires an explicitly
pre-enrolled collector stream and fails closed if local/collector state does
not reconcile.
The local head can be altered with the
records by a privileged database actor; even a consistent read is not proof
without an independently retained checkpoint. A missing stream must not be
silently treated as a fresh stream in a real deployment; collector enrollment
and recovery must independently detect replacement or deletion. The storage
prototype itself cannot prove that a stream has never existed.

There is no scheduled ledger deletion. A database administrator can still
change or delete data; migration downgrade explicitly drops these tables and
**destroys the local ledger**. Do not downgrade an installation containing
audit records without an independently verified preservation and recovery
procedure. Database role grants, immutable retention, and protected archives
remain deployment work.

## Isolated checkpoint dispatcher

Migration `0016_audit_checkpoint` stores a local acknowledged sequence and
digest on each RLS-protected stream and a database-generated `recorded_at` on
each record. A fenced dispatcher reads the next contiguous checkpoint in one
transaction, sends it without a database transaction or lock held, then starts
a new fenced transaction to persist the exact acknowledgement. The client
rejects a response that does not match the request. The repository checks the
local record and preceding acknowledgement before advancing; duplicate
acknowledgements are idempotent and gaps or conflicts fail. A lost response or
a failure before local commit leaves the checkpoint eligible for an exact retry.
Concurrent dispatchers may send duplicates; the collector must implement the
duplicate contract. A new leader can retry after a stale leader's remote send.
An isolated worker repeatedly calls this primitive, retries network errors,
timeouts and HTTP 408, 429 or 5xx responses with a delay and a warning that
excludes response details. Other statuses (including 401, 403, 404 and 409),
malformed or mismatched acknowledgements, stale leadership, database errors,
and ledger inconsistencies are propagated to its supervisor.
It wakes periodically when idle, sends without holding database locks, and
honors shutdown. The worker is wired into the opt-in leader runtime and
does not by itself prove collector health or deployed independence.
An isolated wrapper performs one fenced collector-head reconciliation before
starting the worker, rejecting missing or inconsistent state. This is a
point-in-time comparison, not a complete startup or recovery protocol; the
wrapper does not establish collector durability, ongoing availability, or
protected-operation coverage.

The repository also exposes an isolated, read-only reconciliation primitive.
Given a checkpoint supplied by its caller, it locks the stream, verifies every
local record from genesis and the local head, compares the complete checkpoint
with its matching record, and validates local acknowledgement state. It rejects
an absent or mismatched checkpoint and an external sequence behind the local
acknowledgement. Its report distinguishes the external sequence, local
acknowledged sequence and count of later unanchored records. An external
sequence ahead of local acknowledgement can occur after a lost response or a
database restore; the report does not determine which, advance progress, or
authorize recovery. An empty local stream cannot match a checkpoint.

The raw repository primitive assumes the caller independently obtained the
**current collector head**, authenticated it, and authorized its use for the
intended tenant and stream. An isolated wrapper can read the collector head
outside the database transaction and compare it under a fenced transaction.
For an explicitly pre-enrolled empty collector stream, it accepts only a
matching, already-initialized, empty local stream; it rejects a nonempty local
stream rather than inferring recovery is safe. The collector binding must be
established independently by a customer administrator, never silently created
by Sentinel during startup. This check is not implemented as a startup gate.
Neither mechanism proves the collector is honest or independently durable.
A valid older checkpoint can appear to match if
local acknowledgement state was also rolled back; a point-in-time comparison
does not remain valid after the transaction ends. The collector contract does
not yet define the enrollment administration API, trustworthy empty-stream
proof after simultaneous state loss, or a recovery
authorization process. Consequently this check must not be used
alone to admit protected operations or declare startup safe.

The local acknowledgement is mutable database state, **not an independent
anchor** or proof of collector retention. The repository cannot prove a
caller actually sent a checkpoint; only the dispatcher with a trustworthy
collector client follows that path. Restoring a database or losing collector
state requires independent reconciliation, enrollment and recovery procedures
that are not implemented. Empty local backlog does not prove that the collector
is healthy or that its state agrees with Sentinel.

The isolated age check locks the stream until its calling transaction ends and
blocks at 60 seconds or later based on the database insertion time of the next
unacknowledged record, not its caller-supplied occurrence time. It rejects a
future timestamp and permits an empty backlog, but does not check collector
health or enrollment. The insertion timestamp precedes commit, conservatively
counting transaction time when the database clock is accurate. Database
clock jumps, restore, long-running transactions, and tampering can invalidate
this measurement; the check alone does not establish a safe production gate.
Records that existed before migration `0016` receive a 1970 timestamp so that
their unknown age fails closed. Downgrading `0016` discards acknowledgement
progress and timestamps; do not downgrade a ledger without a preservation and
independently verified recovery procedure.

## Outstanding integration

Production action coverage, transaction boundaries, trustworthy time and
startup/recovery semantics, bounded-lag enforcement, persistent retry worker, metrics, recovery protocol and
collector deployment remain to be implemented and tested. Protected
operations are not yet universally covered. No checkpoint is sent by the
current runtime, and no existing event is retroactively protected.
