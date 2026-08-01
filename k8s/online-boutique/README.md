# Online Boutique on the Phase 0 EKS cluster

Google's open-source e-commerce demo (11 microservices, gRPC, polyglot) — the
target workload Sentinel investigates and remediates. This is deployment
notes, not a new Helm chart: Online Boutique ships its own.

## 1. Point kubectl at the new cluster

```bash
# from infra/aws/, after terraform apply
terraform output -raw configure_kubectl | bash
kubectl get nodes   # sanity check
```

## 2. Get the app

```bash
git clone --depth 1 --branch v0 https://github.com/GoogleCloudPlatform/microservices-demo.git
cd microservices-demo
```

## 3. Deploy it

Two options — pick one:

**Helm (matches this project's decision in the architecture doc), from the
chart in the repo itself.** Google marks this chart experimental; it has
worked fine in practice, but if you hit chart issues, fall back to option B.

```bash
kubectl create namespace online-boutique
cd helm-chart
helm upgrade onlineboutique . --install --namespace online-boutique
```

**Option B — Kustomize (the more battle-tested path in this repo):**

```bash
kubectl apply -k kustomize/base -n online-boutique
```

## 4. Verify

```bash
kubectl get pods -n online-boutique
# wait for everything to reach Running, ~2-3 minutes on t3.medium nodes
```

## 5. Look at it (without provisioning a public load balancer yet)

Keep the frontend internal for Phase 0 — no need to pay for a public ALB/ELB
just to look at the app locally:

```bash
kubectl port-forward -n online-boutique svc/frontend 8080:80
# open http://localhost:8080
```

Online Boutique also ships its own Locust-based load generator, deployed as
part of the same chart/kustomize base — that's what gives Sentinel's
Monitoring/Logging agents real traffic to reason about later, and it's also
what will make the Chaos Mesh fault in `../chaos-mesh/` actually visible as
degraded checkout behavior rather than a silent, traffic-free failure.

## 6. Then inject the one Phase 0 fault

See `../chaos-mesh/cartservice-pod-failure.yaml`.
