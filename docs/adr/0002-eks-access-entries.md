# ADR 0002 — EKS access entries (not aws-auth ConfigMap)

**Status:** Accepted (Phase 0)
**Date:** 2026-01

## Context

EKS has two ways to grant cluster access to IAM principals: the legacy
`aws-auth` ConfigMap (in-cluster, YAML, one editor at a time, subject to
race conditions) and access entries (managed via the EKS control plane and
first-class Terraform resources).

## Decision

Use access entries exclusively (`authentication_mode = "API"` in the module).
Grant cluster-admin to one bootstrap principal via an access entry; add
narrower entries per role/team as the project grows.

## Consequences

**Positive.** No ConfigMap editing under contention. Auditable through
CloudTrail. Every access grant is Terraform-managed — no drift between
declared and actual state. Access-scope tiers (cluster-admin, view, edit)
are AWS-managed, not hand-rolled RBAC.

**Negative.** Requires EKS control plane version ≥ 1.28 (fine — module
default is 1.31).

## References

- [AWS: EKS access entries](https://docs.aws.amazon.com/eks/latest/userguide/access-entries.html)
- `infra/aws/main.tf`
