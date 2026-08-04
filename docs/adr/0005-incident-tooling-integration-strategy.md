# ADR 0005 — Incident tooling integration strategy

**Status:** Accepted (Phase 1)
**Date:** 2026-08

## Context

Enterprises don't run one incident tool — they run several. Alerts fire in
Prometheus/Datadog/New Relic, on-call routes through PagerDuty/Opsgenie,
tickets live in Jira/ServiceNow, customer status goes on Statuspage,
war rooms happen in Slack/Teams. A platform-engineering system that
ignores this ecosystem is a lab project. One that tries to integrate with
all of it before Phase 1 is real never ships.

Two architectural stances are possible:

**Sentinel-uses-a-tool.** PagerDuty (or similar) owns the incident
lifecycle. Sentinel is a bot that reads incidents from the external
system, investigates them, posts findings back. External tool is the
record of truth.

**Sentinel-is-the-tool.** The `incidents` table (ADR 0004) is the record
of truth. External tools *feed* Sentinel (ingestion) and *receive updates
from* Sentinel (egress). Sentinel is a complete product; the external
tools are its integrations.

Both are honest positions, and the choice cascades: it determines
whether Sentinel is a bot or a product, whether the SaaS pitch is
"add-on to your existing stack" or "the autonomous SRE," and whether ADR
0004's schema decisions are load-bearing or vestigial.

## Decision

**Sentinel-is-the-tool.** Every incident lives in Sentinel's own
`incidents` table. External systems are integrations, not owners.

**Deliberate deferral of integrations.** Phase 1 ships only what's needed
for the walking skeleton (Alertmanager webhook + CLI + Slack for
approvals). The full ingestion and egress catalog is scheduled as a
distinct phase — **Phase 5.5 — Incident tooling integrations** — between
GitOps (Phase 5) and the full agent roster (Phase 6). This ADR names the
full plan so it's on the roadmap rather than an implicit gap.

## Why this is the stronger position

- **Product, not bot.** For the "eventual SaaS" goal, being the record of
  truth is the difference between a real product and a plugin. Plugins
  don't have moats; products do. The autonomous investigation loop plus
  the memory model plus the event log are the moat.
- **ADR 0004 already presumes it.** The `incidents`/`events`/`outbox`
  schema is designed as an authoritative store. Reversing to a bot
  architecture would make most of ADR 0004 vestigial.
- **Integrations become additive, not architectural.** New tool arrives?
  Write an ingester or egress adapter, no schema change, no agent change.
  If Sentinel were a bot on top of PagerDuty, adding Opsgenie support
  would be an architecture change.
- **Enterprise procurement.** Companies buy systems that own their data.
  A tool where "your incident history lives in someone else's DB and we
  read from it" is a harder sell than "your incident history lives here,
  in a system you control, and here are our integrations."

## Integration catalog

Two-way integrations, split by direction:

### Ingestion — creates or updates incidents in Sentinel

| Source | Mechanism | Phase | Notes |
|---|---|---|---|
| **Prometheus Alertmanager** | Webhook receiver | **1** | Already scoped |
| **Manual CLI / Dashboard** | Direct API | **1** | ADR 0004 amendment |
| **Grafana alerting** | Webhook receiver | 2 | Comes for free with the stack we're already deploying |
| **PagerDuty** | Events API v2 subscription + webhooks | 5.5 | Free developer tier, no credit card |
| **Opsgenie** | Webhook + REST API | 5.5 | Free tier for teams up to 5 |
| **Datadog** | Webhook | 5.5 | Trial only; document the shape, ship on request |
| **Slack `/sentinel report`** | Slash command → API | 5.5 | Uses Slack MCP for read-side, custom webhook for slash command |
| **Jira Service Management** | REST API polling for new tickets | 5.5 | Free tier for small teams; useful for ticket-driven ops |
| **ServiceNow ITSM** | REST API polling | 5.5+ | Deferred beyond 5.5 unless demand: cost, and evaluation is harder solo |
| **Microsoft Teams `/sentinel report`** | Bot Framework | 5.5+ | Behind Slack in priority — same feature, different chat platform |

### Egress — updates external systems from Sentinel

| Target | Mechanism | Phase | Notes |
|---|---|---|---|
| **Slack** | MCP for messaging + custom webhook for interactivity | **1** | Approval notifications; ADR 0006 covers the flow |
| **PagerDuty** | Events API v2 (create / acknowledge / resolve) | 5.5 | Bidirectional: ingest incidents from PagerDuty *and* update PagerDuty as Sentinel progresses |
| **Jira / ServiceNow** | REST API — create ticket, attach RCA, close on resolution | 5.5 | Ticket-driven orgs need this to consider the tool |
| **Statuspage** | REST API — auto-post incident status | 5.5 | Free tier; adds real customer-facing value |
| **Microsoft Teams** | Adaptive cards via webhook | 5.5+ | Behind Slack; Teams orgs need parity |
| **Email digest** | AWS SES | 6+ | Simple, cheap, deferred until it's actually asked for |

### Not planned, deliberately

- **Building our own on-call scheduler.** PagerDuty and Opsgenie do this
  well; competing on this feature is a bad use of engineering time and
  makes the tool less appealing (why would an enterprise switch schedulers
  to buy an investigation tool?). Sentinel integrates with schedulers,
  doesn't replace them.
- **Direct SMS/voice paging.** Same reason. Delegate to the on-call tools.
- **In-tool chat.** Slack and Teams exist; the incident lives in Sentinel,
  the conversation lives where the team already is.

## Free / trial tier strategy

Nearly every enterprise incident tool has a free or developer tier
suitable for building and testing the integration. What to expect,
concretely:

| Tool | Free tier reality | Trial fallback |
|---|---|---|
| PagerDuty | Free developer account, unlimited events for testing, no credit card | 14-day full-team trial |
| Opsgenie | Free forever for teams up to 5 | — |
| Statuspage | Free tier with limitations | Atlassian Cloud trial |
| Jira Service Management | Free for up to 3 agents | Standard/Premium trials |
| Grafana Alerting | Comes with Grafana OSS (already in our stack) | — |
| Slack | Free tier fine for building an app | — |
| Datadog | 14-day trial only; no free tier for the API | Document the shape, integrate on request |
| New Relic | 100 GB/month free ingest | — |
| ServiceNow | Personal Developer Instance (free) | Enterprise trial |

For Phase 5.5, we build against free tiers, and only touch the trial-only
tools (Datadog, ServiceNow-enterprise) if there's a real reason (a
concrete conversation with someone who runs one).

## Ingestion abstraction

Every ingester conforms to one interface:

```python
class Ingester(Protocol):
    async def receive(self, raw: bytes, headers: dict) -> IncidentTrigger:
        """Turn a raw HTTP payload into a normalized IncidentTrigger event.

        Returns an IncidentTrigger that the Supervisor agent's entry point
        knows how to consume. The concrete event_type on the event log
        depends on the source: AlertReceived for monitoring tools,
        IncidentReportedManually for humans, IncidentImported for
        external incident tools (PagerDuty, Opsgenie, ServiceNow, Jira).
    """
```

This means adding a new ingester in Phase 5.5+ is one file plus a URL
route plus tests. Not an architecture change.

## Egress abstraction

Mirror pattern for egress:

```python
class EgressAdapter(Protocol):
    async def on_event(self, event: Event) -> None:
        """Called by the outbox relay for every event the adapter
        subscribed to. Adapters filter which event types they care about
        and translate them into their target system's API calls."""
```

The Slack adapter (Phase 1) subscribes to `ApprovalRequested`. A future
PagerDuty adapter would subscribe to `IncidentCreated`, `ApprovalGranted`,
`RemediationExecuted`, and `IncidentClosed`, translating each into a
PagerDuty Events API call.

## Consequences

**Positive.**
- Positions Sentinel as a product, not a plugin. Matches the SaaS goal.
- ADR 0004's schema decisions become load-bearing, not speculative.
- Two well-defined extension points (`Ingester` and `EgressAdapter`) that
  every future integration slots into cleanly.
- The deferred-integrations list is public and specific — enterprise
  evaluators can see the plan rather than assuming it doesn't exist.

**Negative / risks.**
- Sentinel-is-the-tool means we own the incident lifecycle end-to-end,
  including the UX for reporting and reviewing incidents. That's real work
  (dashboard in Phase 7). Not building it makes the CLI-only Phase 1-6
  version look less complete than it would as a PagerDuty bot.
- "We integrate later" is a promise that has to be honored. Phase 5.5 has
  to actually happen; if the roadmap slips past Phase 5.5 without shipping
  it, the enterprise story is words, not code.

## Roadmap change

Adding **Phase 5.5 — Incident tooling integrations** between GitOps
(Phase 5) and full roster + eval (Phase 6). Duration: 3 weeks (part-time),
7-10 working days (full-time). Ships:

- PagerDuty bidirectional integration (ingest + egress)
- Opsgenie ingestion
- Grafana alerting webhook (usually a Phase 2 pickup for free with the
  stack; formally called out here)
- Jira / ServiceNow bidirectional (create ticket, attach RCA, close)
- Statuspage egress
- Slack slash command for manual reporting
- One deliberate no-op: no Datadog, no Microsoft Teams, no ServiceNow
  Enterprise unless someone asks

The architecture doc will be updated with this phase in the next
regeneration.

## References

- ADR 0004 (Incident data model — this ADR presumes it)
- Architecture doc §3 (MCP Integration Map) and §11 (Phased Roadmap)
- [PagerDuty Events API v2](https://developer.pagerduty.com/docs/events-api-v2/overview/)
- [Opsgenie API](https://docs.opsgenie.com/docs/api-overview)
