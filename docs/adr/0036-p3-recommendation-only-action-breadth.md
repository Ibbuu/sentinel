# ADR 0036: P3 Recommendation-Only Action Breadth

Status: Accepted (local implementation; external MCP validation pending)

## Context

P3 widens the incident domains to GitOps, Terraform and database evidence.
Direct writes remain incompatible with the trust boundary until every permitted
action proves grounding, authorization, auditability, reversibility and
independent verification.

## Decision

Add capability-neutral P3 providers for GitOps, Terraform and Database:

- GitOps: draft manifest or PR intent only.
- Terraform: plan/dry-run only.
- Database: read-only investigation and human write recommendation.

No P3 provider may apply, merge or execute writes in this phase. Provider
responses must contain a bounded summary, rollback note and verification steps.
Live GitHub, Terraform, database and AWS integrations require separate MCP
server contracts and deployed credential validation.

## Consequences

P3 increases evidence coverage without widening write authority. Synthetic HTTP
Docker services enable local provider, schema and routing tests. Live provider
authentication, merge workflows and database write safety remain deferred.
