# Phase 1 acceptance runbook (apply → run → destroy)

The one live session that certifies Phase 1 (design §9). Everything here is
**live and costs money** — follow it top to bottom in one sitting and run the
teardown at the end. Estimated cost for a ~3–4h run: a few dollars (see
`README`/chat cost notes); left running it is ~$270–330/month.

> **Before anything:** set an AWS Budgets alarm (e.g. $20) as cheap insurance.

## 0. Prerequisites

- Tools: `terraform` (>=1.9), `kubectl`, `helm`, `aws` CLI (configured —
  `aws sts get-caller-identity` works), `jq`, and the Python env from `agents/`.
- The selected LLM provider's key in `agents/.env` (ADR 0010): `OPENAI_API_KEY`
  with `SENTINEL_LLM_PROVIDER=openai` (the accepted default), or
  `ANTHROPIC_API_KEY`. The graph makes real, paid calls.
- Your public IP: `curl -s https://checkip.amazonaws.com`.

> **Note:** the `-m e2e` acceptance suite (`tests/e2e/test_acceptance.py`) now
> induces **real** faults via `kubectl` and asserts the intelligent outcomes
> (OOM→closed, ImagePull→escalated, healthy→resolved, reject→failed_awaiting_human,
> manual, dedup) — not the old "delete a pod" flow. A live Alertmanager rule and
> a live Slack notification remain the two open §9 items.

## 1. Provision AWS (Terraform)

```bash
cd infra/aws
cp terraform.tfvars.example terraform.tfvars   # set admin_cidr_blocks = ["<your-ip>/32"]
terraform init
terraform apply        # ~15-20 min (EKS is the slow part)
```

This creates VPC, EKS, RDS Postgres 16, S3, KMS, and the Secrets Manager
entries. Note for teardown: `rds.tf` sets `deletion_protection = true` and a
final snapshot — §8 relaxes that before destroy.

```bash
# Point kubectl at the new cluster.
terraform output -raw configure_kubectl | bash
kubectl get nodes      # sanity
```

## 2. Cluster security baseline

```bash
kubectl apply -f ../../k8s/security/namespaces.yaml        # online-boutique, sentinel-system, chaos-mesh (+ PSA)
kubectl apply -f ../../k8s/security/network-policies.yaml  # default-deny
```

## 3. Install the in-cluster tooling

**MCP servers** (`k8s/mcp-servers/README.md` — pin `<CHART_VERSION>`):

```bash
helm install k8s-mcp-readonly oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  -n sentinel-system --version <CHART_VERSION> -f ../../k8s/mcp-servers/readonly-values.yaml
kubectl apply -f ../../k8s/mcp-servers/readonly-rbac.yaml
helm install k8s-mcp-write oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  -n sentinel-system --version <CHART_VERSION> -f ../../k8s/mcp-servers/write-values.yaml
kubectl apply -f ../../k8s/mcp-servers/write-rbac.yaml
```

**Online Boutique** (`k8s/online-boutique/README.md`): clone the repo and
`helm upgrade --install` (or kustomize) into `online-boutique`.

**Chaos Mesh** (controller — NOT yet in `k8s/`; install it here):

```bash
helm repo add chaos-mesh https://charts.chaos-mesh.org
helm install chaos-mesh chaos-mesh/chaos-mesh -n chaos-mesh --version <CHART_VERSION>
```

**Monitoring** (`k8s/observability/README.md §1`):

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace --version <CHART_VERSION> \
  -f ../../k8s/observability/kube-prometheus-stack.values.yaml
```

## 4. Reach the private data plane from your laptop (decision)

RDS is in private subnets and its security group only admits the **EKS nodes**
(`rds.tf`). The local API (ADR 0006 decision 1) and the migration therefore
**cannot reach RDS directly**. Pick one for the demo window:

- **Recommended — port-forward through a throwaway proxy pod** (no security
  change):
  ```bash
  RDS_HOST=$(cd infra/aws && terraform output -raw rds_endpoint | cut -d: -f1)
  kubectl run pgproxy -n sentinel-system --image=alpine/socat --restart=Never -- \
    tcp-listen:5432,fork,reuseaddr tcp-connect:${RDS_HOST}:5432
  kubectl port-forward -n sentinel-system pod/pgproxy 5432:5432 &   # localhost:5432 → RDS
  ```
- **Or** temporarily add your IP to the RDS security group (weakens the
  "nodes-only" posture — revert after; a conscious choice, not a default).

Keep a second terminal port-forwarding the MCP servers so the local API/graph
can reach them:
```bash
kubectl port-forward -n sentinel-system svc/k8s-mcp-readonly 8080:8080 &
kubectl port-forward -n sentinel-system svc/k8s-mcp-write   8081:8080 &
```

## 5. Build the database URL and migrate

The password is in the AWS-managed secret; connection metadata is in ours
(ADR 0009):

```bash
cd infra/aws
CONN=$(aws secretsmanager get-secret-value --secret-id sentinel-phase0/rds/connection --query SecretString --output text)
PWD_ARN=$(terraform output -raw rds_master_secret_arn)
DBPASS=$(aws secretsmanager get-secret-value --secret-id "$PWD_ARN" --query SecretString --output text | jq -r .password)
DBUSER=$(jq -r .username <<<"$CONN"); DBNAME=$(jq -r .dbname <<<"$CONN")
# Via the proxy from §4, host/port are localhost:5432:
export SENTINEL_DATABASE_URL="postgresql+psycopg://${DBUSER}:${DBPASS}@localhost:5432/${DBNAME}"

cd ../../agents && alembic upgrade head        # 0001 → 0004 against real RDS
```

> Per design §6.2, any DDL that fails on real Postgres 16 is a chat
> conversation, not a silent fix.

## 6. Configure and start the API (local)

```bash
export SENTINEL_S3_BUCKET=$(cd infra/aws && terraform output -raw rca_bucket_name)
export SENTINEL_ALERT_WEBHOOK_TOKEN="$(openssl rand -hex 24)"   # ADR 0008
export SENTINEL_K8S_MCP_READONLY_URL="http://localhost:8080"
export SENTINEL_K8S_MCP_WRITE_URL="http://localhost:8081"
export SENTINEL_OIDC_ISSUER="https://your-oidc-issuer.example"
export SENTINEL_OIDC_CLIENT_ID="sentinel-cli"
sentinel login
# optional: export SENTINEL_SLACK_WEBHOOK_URL=... (set from Secrets Manager, not .env)
export SENTINEL_API_URL="http://localhost:8000"
python -m sentinel.api.main            # serves on :8000; readyz green after the resume-scan
```

## 7. Run the acceptance

**Simplest / self-contained** — the `-m e2e` tier POSTs the Alertmanager-shaped
payload straight to the webhook, so no Alertmanager reachability is needed:

```bash
cd agents && pytest -m e2e             # happy path, rejection, manual trigger (design §9)
```

**Full real path (optional):** apply the Chaos Mesh fault and let a real
Alertmanager fire — requires solving Alertmanager→local-API reachability (a
reverse tunnel; see `k8s/observability/README.md §2`) and the webhook-token
Secret. Then drive the human step with the CLI:

```bash
kubectl apply -f k8s/chaos-mesh/cartservice-pod-failure.yaml
sentinel approvals pending
sentinel approvals show <id>
sentinel approvals decide <id> --approve --notes "OK"
sentinel incidents show <incident_id>     # status=closed, children linked
```

## 8. Teardown (do not skip)

```bash
# Delete anything that provisions cloud resources outside Terraform first:
helm uninstall kube-prometheus-stack -n monitoring
helm uninstall chaos-mesh -n chaos-mesh
# (Online Boutique + MCP releases too; delete any Service type=LoadBalancer so no ELB lingers.)
kill %1 %2 %3 2>/dev/null; kubectl delete pod pgproxy -n sentinel-system

cd infra/aws
terraform destroy
```

> **Clean teardown:** RDS `deletion_protection` and the final snapshot are now
> variables (`db_deletion_protection`, `db_skip_final_snapshot`) with
> production-safe defaults. For a throwaway demo, set both in `terraform.tfvars`
> **before the first apply** so `destroy` is one step:
> ```hcl
> db_deletion_protection = false
> db_skip_final_snapshot = true
> ```
> If you left the defaults on, first `terraform apply -var db_deletion_protection=false`
> then `terraform destroy -var db_skip_final_snapshot=true`. Confirm in the
> console that the RDS instance, NAT gateways, and EKS cluster are gone — those
> are the cost drivers.

## Open items this run will resolve

- **Alertmanager → local API reachability** (chunk-6 decision 2) — the `-m e2e`
  path sidesteps it; the full path needs a tunnel.
- **DB reachability from the local API** (§4) — proxy pod vs SG allow.
- Any migration/manifest tweak real infra surfaces lands as a small follow-up
  (the chunk-6 iteration buffer).
