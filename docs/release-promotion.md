# Gated release promotion

The repository provides a manual GHCR publication workflow. It builds and
checks the runtime, image and Helm chart only after an operator invokes it.
It does not deploy to a customer cluster. Customer-controlled rollout remains
a separate operation using the maintenance coordinator.

## Promotion sequence

1. Use a protected branch and require normal review and passing CI. Invoke
   `.github/workflows/release-ghcr.yml` manually with a semantic `release_tag`
   and chart `chart_version`.
2. The `validate` job checks naming, Python lint/type/tests and Helm rendering.
   It never publishes artifacts.
3. Configure a GitHub Environment named `production` with at least one required
   reviewer and, where available, prevent self-review. Configure the protected
   branch or deployment policy so only intended release refs can reach it.
   These settings are repository/organization controls, not workflow code.
4. The `publish` job waits for the Environment approval, logs in to GHCR with
   `GITHUB_TOKEN`, builds and pushes a provenance/SBOM image, then packages and
   pushes the Helm chart. The image tag and chart version must be release inputs;
   customers must use the recorded immutable image digest and separately verify
   signatures and artifact provenance.
5. Record the workflow run, commit SHA, image digest and chart digest/version.
   The publication workflow does not prove that a customer registry mirror,
   signature policy, private package server or cluster accepted the artifact.

## Customer release

Customers use a pinned digest and chart version with their reviewed values.
Existing Secrets and Kubernetes MCP credentials remain external prerequisites.
The release must stop the old executor and run the maintenance preflight before
starting replicas. It must not perform a normal rolling upgrade. Follow
`maintenance-upgrades.md` and verify the active tenant, database role, OIDC,
RLS, audit collector enrollment and write-gate state.

This workflow is not an enterprise supply-chain control until the repository
organization, GHCR retention, signing, vulnerability policy, branch protection,
required reviewers and customer mirror policy are independently configured and
audited. It does not deploy AWS infrastructure or customer clusters.
