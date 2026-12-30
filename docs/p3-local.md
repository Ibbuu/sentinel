# P3 local action-breadth validation

P3 is locally available through a Docker-only synthetic provider.

## Start

```powershell
docker compose -f docker-compose.p3.yml up -d
```

Endpoints:

- `GET /healthz`
- `GET /v1/dry-run?capability=gitops`
- `GET /v1/dry-run?capability=terraform`
- `GET /v1/dry-run?capability=database`
- `GET /v1/gitops/pr`
- `GET /v1/terraform/plan`
- `GET /v1/database/read`
- `GET /v1/gitops/pr`
- `GET /v1/terraform/plan`

Stop:

```powershell
docker compose -f docker-compose.p3.yml down
```

## Safety

The service has no GitHub, Terraform or database credentials and returns only
draft/dry-run/recommendation responses. It must not be used to infer that a
live write capability is safe or available.

## Live synthetic validation

The Docker service was exercised locally with:

- `GET /healthz`
- `GET /v1/dry-run?capability=gitops`
- `GET /v1/dry-run?capability=terraform`
- `GET /v1/dry-run?capability=database`

GitOps, Terraform and Database returned draft/dry-run output. An unknown
`aws` capability returned HTTP 400. The container was stopped after validation;
it has no retained state or external credential access.

Additional endpoint checks verified that a GitOps response marked `applied=false`
and `merged=false`, Terraform returned `applied=false`, and Database returned
`wrote=false` with read-only queries.
