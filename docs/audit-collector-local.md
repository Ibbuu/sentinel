# Local Docker audit collector

The repository includes a deliberately small, independent SQLite-backed audit
collector for local development and Docker testing. It is not a production
customer collector and does not establish independent custody or retention.

## Start

Set a 32-character-or-longer local bearer token in the shell, then start the
container:

```powershell
$env:AUDIT_COLLECTOR_TOKEN = "<local-test-token-at-least-32-chars>"
docker compose -f docker-compose.audit.yml up -d
```

The service listens only on `127.0.0.1:8001`. `/healthz` is unauthenticated.
Checkpoint and enrollment endpoints require `Authorization: Bearer <token>`.
Checkpoint data is stored in the `audit-collector-data` named volume.

## Enroll and test

The tenant and stream must be enrolled before any checkpoint is accepted:

```powershell
$tenant = "00000000-0000-0000-0000-000000000001"
$stream = "00000000-0000-0000-0000-000000000002"
$headers = @{ Authorization = "Bearer $env:AUDIT_COLLECTOR_TOKEN" }

Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8001/v1/audit/enrollments?tenant_id=$tenant&stream_id=$stream" `
  -Headers $headers
```

The checkpoint and head URLs are:

- `POST /v1/audit/checkpoints`
- `GET /v1/audit/checkpoints?tenant_id=<uuid>&stream_id=<uuid>`

GET requests require `X-Sentinel-Audit-Nonce: <32 lowercase hex characters>`.
The response echoes that nonce and returns `head: null` for an empty stream or
the exact latest accepted checkpoint.

## Local HTTPS validation

For a loopback HTTPS proxy, start:

```powershell
$env:AUDIT_COLLECTOR_TOKEN = "<local-test-token-at-least-32-chars>"
$env:AUDIT_TLS_DIR = "<absolute-directory-containing-collector.crt-and-collector.key>"
docker compose -f docker-compose.audit-tls.yml up -d
```

The TLS listener is `127.0.0.1:8443`. The mounted certificate is
self-signed and for local validation only; use `curl --insecure` or install the
certificate in the test trust store. Generate it under a private local
directory and set `AUDIT_TLS_DIR` explicitly; the private key must not be
committed or reused as a production credential.

Stop the HTTPS topology with:

```powershell
docker compose -f docker-compose.audit-tls.yml down
```

## Persistence and restart

The SQLite database is in `/data/audit-collector.sqlite3` inside the named
volume. A container restart preserves enrollment and accepted checkpoints.
Deleting or recreating the volume deletes independent audit state. Snapshot,
backup and restore the volume only through an operator-approved procedure.
Never replace an enrollment or reset a stream silently.

## Limitations

- HTTP is loopback-only in the Compose file; production access must use
  authenticated HTTPS and a separately managed certificate.
- SQLite is local service storage, not an independently administered anchor.
- The enrollment API has no database identity, customer authorization, audit
  logging or two-person control.
- The service performs no source database snapshot verification or retention
  immutability.
- Token rotation, revocation, multiple credential support and encrypted
  backups are not implemented.
- The named volume is not a tested disaster-recovery copy.

Stop and remove the local container without removing retained data:

```powershell
docker compose -f docker-compose.audit.yml down
```
