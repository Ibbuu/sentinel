const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, AlignmentType,
  Table, TableRow, TableCell, WidthType, BorderStyle, ShadingType,
  ImageRun, TableOfContents, PageBreak, LevelFormat, PageOrientation,
  convertInchesToTwip, VerticalAlign,
} = require("docx");

const NAVY = "1F3864";
const ACCENT = "2E5395";
const GRAY = "595959";
const TRUST_ORANGE = "9E5B10";

const h1 = (text) => new Paragraph({
  heading: HeadingLevel.HEADING_1,
  spacing: { before: 320, after: 160 },
  children: [new TextRun({ text, color: NAVY, bold: true })],
});
const h2 = (text) => new Paragraph({
  heading: HeadingLevel.HEADING_2,
  spacing: { before: 240, after: 120 },
  children: [new TextRun({ text, color: ACCENT, bold: true })],
});
const body = (text) => new Paragraph({
  spacing: { after: 160 },
  children: [new TextRun({ text, color: "222222" })],
});
const quote = (text) => new Paragraph({
  spacing: { before: 120, after: 200 },
  indent: { left: 720, right: 720 },
  children: [new TextRun({ text, italics: true, color: TRUST_ORANGE, size: 22 })],
});
const bullets = (items) => items.map((t) => new Paragraph({
  numbering: { reference: "bullets", level: 0 },
  spacing: { after: 80 },
  children: [new TextRun({ text: t, color: "222222" })],
}));
const caption = (text) => new Paragraph({
  alignment: AlignmentType.CENTER,
  spacing: { before: 120, after: 240 },
  children: [new TextRun({ text, italics: true, color: GRAY, size: 20 })],
});

function headerCell(text, width) {
  return new TableCell({
    width: { size: width, type: WidthType.DXA },
    shading: { type: ShadingType.CLEAR, fill: ACCENT },
    verticalAlign: VerticalAlign.CENTER,
    margins: { top: 100, bottom: 100, left: 120, right: 120 },
    children: [new Paragraph({ children: [new TextRun({ text, bold: true, color: "FFFFFF", size: 20 })] })],
  });
}
function bodyCell(text, width, shadeFill) {
  return new TableCell({
    width: { size: width, type: WidthType.DXA },
    shading: shadeFill ? { type: ShadingType.CLEAR, fill: shadeFill } : undefined,
    verticalAlign: VerticalAlign.CENTER,
    margins: { top: 90, bottom: 90, left: 120, right: 120 },
    children: [new Paragraph({ children: [new TextRun({ text, size: 20, color: "222222" })] })],
  });
}
function makeTable(headers, widths, rows) {
  const tableRows = [
    new TableRow({ tableHeader: true, children: headers.map((h, i) => headerCell(h, widths[i])) }),
    ...rows.map((r, idx) => new TableRow({
      children: r.map((c, i) => bodyCell(c, widths[i], idx % 2 === 1 ? "F2F2F2" : undefined)),
    })),
  ];
  return new Table({
    width: { size: widths.reduce((a, b) => a + b, 0), type: WidthType.DXA },
    columnWidths: widths,
    rows: tableRows,
    borders: {
      top: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
      bottom: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
      left: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
      right: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
      insideHorizontal: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
      insideVertical: { style: BorderStyle.SINGLE, size: 2, color: "BFBFBF" },
    },
  });
}

const coverChildren = [
  new Paragraph({ spacing: { before: 2400 }, alignment: AlignmentType.CENTER,
    children: [new TextRun({ text: "PROJECT SENTINEL", bold: true, size: 64, color: NAVY })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 240, after: 120 },
    children: [new TextRun({ text: "The autonomous SRE for production Kubernetes", size: 30, color: ACCENT })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 2000 },
    children: [new TextRun({ text: "Master Architecture, Product Principles & Roadmap", size: 24, color: GRAY, italics: true })] }),
  new Paragraph({ alignment: AlignmentType.CENTER,
    children: [new TextRun({ text: "Version 4 — post-Phase-1, product pivot, layered P0 foundation", size: 20, color: GRAY })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 4000 },
    children: [new TextRun({ text: "Trust over autonomy. Act where safe. Recommend where not.", size: 22, color: TRUST_ORANGE, italics: true })] }),
  new Paragraph({ children: [new PageBreak()] }),
  h1("Table of Contents"),
  new TableOfContents("Table of Contents", { hyperlink: true, headingStyleRange: "1-1" }),
  new Paragraph({ children: [new PageBreak()] }),
];

const layer1 = [
  h1("1. What Sentinel is"),
  body("Sentinel is an autonomous SRE that runs on a customer's production Kubernetes cluster and resolves operational incidents the way a senior engineer would — investigate, diagnose, propose a fix with a risk assessment and rollback plan, seek human approval before writing anything, apply the fix, verify recovery, and write the RCA. Where it cannot safely act, it recommends and escalates."),
  quote("Trust is the product. Every design decision is defensible against the question: does this build trust or erode it?"),
  h2("Who this is for"),
  body("Platform-engineering and SRE teams at companies operating production Kubernetes who spend disproportionate on-call time on recurring incident classes — pod crashes, config errors, resource pressure, quota exhaustion — and want an assistant that can genuinely resolve routine cases and prepare exceptional ones for a human. The specific customer segment (enterprise, mid-market, prosumer) is an open question with an ADR deadline before P0a ends — see docs/open-questions.md and \u00a78."),
  h2("What makes it different"),
  ...bullets([
    "General reasoning, not a playbook: the agent diagnoses the root cause and picks from the full SRE-scoped remediation toolset. It generalises to failures no one wrote a playbook for \u2014 config errors, quota exhaustion, unschedulable pods \u2014 rather than executing a fixed decision tree.",
    "Act where safe, recommend where not: the agent applies fixes it can verify against a bounded blast radius. Cluster-scoped resources, nodes, cloud infrastructure, and database schemas become recommendations or GitOps pull requests, never applied changes.",
    "Trust-first architecture: read-only investigation by default; structured approval with risk score, rollback plan, and named verification checks before any write; capped remediation attempts; consecutive-stable verification before an incident closes; regression evals gating every release.",
    "Provider-agnostic reasoning: the LLM behind every agent is config-selectable (OpenAI as current default, Claude, others via LangChain BaseChatModel) \u2014 never a source of lock-in.",
    "Multi-tenant by construction: tenant scoping is a schema-level property from Phase 1, not something bolted on to a single-customer prototype.",
  ]),
  h2("What ships and when"),
  body("Phase 1 (built and proven live on EKS): the single-tenant core with real intelligent remediation. P0 (next, split into three sub-phases): the product foundation \u2014 real auth, enforced multi-tenancy, in-cluster HA deployment, credential security, cost governance. P1: Critic agent and regression eval harness. P2 onwards: evidence depth via Grafana MCP (closes the application-runtime blind spot), GitOps-based action breadth, memory, operator dashboard, scale. \u00a712 has the full sequence with durations."),
];

const imgBuffer = fs.readFileSync("/home/claude/sentinel_architecture.png");
const diagramSection = {
  properties: {
    page: {
      size: { width: convertInchesToTwip(11), height: convertInchesToTwip(8.5) },
      orientation: PageOrientation.LANDSCAPE,
      margin: { top: 720, bottom: 720, left: 720, right: 720 },
    },
  },
  children: [
    h1("System Architecture"),
    new Paragraph({
      alignment: AlignmentType.CENTER,
      children: [new ImageRun({ type: "png", data: imgBuffer, transformation: { width: 940, height: 501 } })],
    }),
    caption("Figure 1 \u2014 Sentinel deployed into a customer's EKS cluster. Purple = orchestration & decision. Teal = evidence & action agents. Amber = human-in-the-loop and safety gates. Pink = MCP boundaries (least-privilege). Cyan = provider-agnostic LLM. Dashed edges are cross-cutting; solid edges are the primary happy-path flow. Phase tags (P1\u2013P5) mark agents scheduled after Phase 1's shipped scope."),
  ],
};

const layer2a = [
  h1("2. Governing Principles"),
  body("These are load-bearing product principles. Every architectural decision downstream is testable against them. When two principles conflict, trust wins."),
  h2("2.1 Trust over autonomy"),
  body("The product's differentiator is that operators can trust it to run against production. Every feature that increases autonomy at the cost of trust is the wrong trade. Concretely: capped remediation attempts before escalation; consecutive-stable verification before closing; structured approval payloads with risk score, rollback plan, and named verification checks; a regression eval harness (P1) that gates every release."),
  h2("2.2 Act where safe, recommend where not"),
  body("The agent applies fixes it can verify against a bounded blast radius \u2014 namespaced resources, workload restarts, resource-quota adjustments, configmap edits. It does not apply changes to cluster-scoped resources, nodes, cloud infrastructure, database schemas, or anything requiring privileged access. Those become recommendations delivered to a human or, in P3, GitOps pull requests. This is a product commitment, not a limitation: an SRE tool that promises to touch nodes autonomously is a product no one should buy."),
  h2("2.3 General reasoning, not playbooks"),
  body("The agent diagnoses from evidence and selects an action from the general SRE toolset. It does not run a fixed decision tree. Playbooks scale linearly with engineering time; a diagnosing agent generalises to failures no one thought to write a playbook for. This is why Phase 1 grew intelligent remediation beyond the walking-skeleton spec \u2014 the general-reasoning approach worked in practice, so the plan followed the result (\u00a74, ADR 0013)."),
  h2("2.4 Multi-tenant and least-privilege by construction"),
  body("Every persisted row carries a tenant_id from day one (baked in during Phase 1's chunk 1 migration). Every cluster credential is per-tenant, never shared. Every MCP server binding is scoped by RBAC to what its consumer actually needs \u2014 the write Kubernetes MCP server runs against a namespaced Role, not a ClusterRole, and cannot touch nodes or cluster-scoped resources even if the LLM asks it to. Row-level security enforcement of the tenant_id column lands with P0a."),
  h2("2.5 Prove it continuously"),
  body("Live end-to-end tests against a real cluster gated Phase 1 acceptance (\u00a75). A regression eval harness (P1) will score incident-resolution quality on a curated corpus and gate every release from then on. Nothing about how the agent reasons is left to trust-me-it-works."),
  h1("3. What Sentinel does not do"),
  body("Naming the non-goals is as important as naming the goals. Sentinel deliberately does not:"),
  ...bullets([
    "Replace an on-call scheduler. It integrates with PagerDuty and Opsgenie; it does not compete with them (ADR 0005).",
    "Apply changes autonomously to cluster-scoped resources, nodes, cloud infrastructure, or persistent-system schemas. Those are recommendations or GitOps PRs, never applied.",
    "Rely on a single LLM provider. The abstraction is a first-class principle, not a fallback (ADR 0010).",
    "Run destructive tools when connected read-only. Read-only vs. write is enforced by two separate MCP server instances with different RBAC bindings and a --read-only server flag; the read-only agent's dependency object literally does not contain a handle to the write client (ADR 0003, ADR 0013).",
    "Auto-resume on process restart. Interrupted-thread approvals are marked resumeable and require an operator to confirm \u2014 a stale approval executing an action against a cluster that has moved on is exactly the failure this guards against (ADR 0007).",
  ]),
];

const driftRows = [
  ["OpenAI (gpt-4o) as default, not Claude", "Anthropic account billing blocked at Phase 1 time; the code is fully provider-agnostic via LangChain BaseChatModel and can switch per-tenant. Not a lock-in.", "ADR 0010"],
  ["Leaf-agent loop = create_react_agent, not Claude Agent SDK", "Kept the runtime provider-agnostic; removed a dependency; single source of ReAct behaviour under LangGraph.", "ADR 0001 amendment"],
  ["SRE-scoped RBAC (broader than pods+deployments)", "Intelligent remediation actually needs to touch services, configmaps, secrets, PVCs, HPAs, PDBs, statefulsets. Still namespaced Role (not ClusterRole), still approval-gated, verified it cannot touch nodes.", "ADR 0013"],
  ["Intelligent remediation shipped in Phase 1", "The Phase 1 spec was restart/scale-with-approval. What runs is diagnose\u2192apply|recommend|escalate against the full SRE toolset. Better product; the plan follows the result.", "ADRs 0012, 0013"],
  ["Verification requires consecutive stable passes", "Discovered the CrashLoopBackOff false-close (a pod briefly Running between crashes). Verification now uses labelSelector scoping and requires several consecutive stable passes.", "ADR 0012"],
  ["Interim episodic memory built then removed", "An interim implementation was built inline, then reverted so memory stays a Phase 4 job done properly (Memory agent + Postgres MCP + pgvector RAG). Discipline win: no drift on memory now.", "\u2014"],
];

const layer2b = [
  h1("4. Phase 1 as built \u2014 accepted drifts from original design"),
  body("Phase 1 shipped with six deliberate deviations from the original plan. All are accepted and documented in ADRs. Full detail in ADRs 0001-amendment, 0010, 0011, 0012, 0013, 0014. Summary:"),
  makeTable(["Drift", "Reason and safeguard", "ADR"], [2500, 5500, 1350], driftRows),
  new Paragraph({ spacing: { before: 200 } }),
  h1("5. Phase 1 verdict"),
  body("Phase 1 ran end-to-end on live EKS. The six-agent chain (Supervisor \u2192 Planner \u2192 Kubernetes \u2192 Risk & Approval \u2192 Automation \u2192 Verification \u2192 RCA sink) with human-approval interrupt/resume, the outbox event log in Postgres, and the sentinel CLI all working against real workloads. The infrastructure it ran on \u2014 VPC, EKS via module v21 with access entries + IMDSv2 + KMS secret encryption, RDS Postgres 16 with AWS-managed rotation, default-deny NetworkPolicies \u2014 was all Terraform-managed and torn down clean to zero cost when the run completed."),
  body("Two acceptance items from the original \u00a79 remain unproven live: a real Alertmanager rule firing into the webhook, and a live Slack approval notification. Both are 30-60 minutes of work each and land as a Phase 1 coda before P0a opens (\u00a712)."),
  body("The known ceiling on Phase 1 as built: it cannot see application-runtime failures \u2014 a pod running but degraded because a dependency it does not health-check is down. This is not a bug in Phase 1; it is what Phase 2 (Monitoring / Logging / Correlation via Grafana MCP) is scheduled to close. Worth naming prominently in demos so a prospect is not surprised in a POC."),
];

const layer3a = [
  h1("6. From portfolio project to product"),
  body("Phase 1 proved the reasoning core works. Turning it into a product a company would pay to run on its production cluster is a materially different engineering problem. The original roadmap deferred auth, multi-tenancy, HA, and credential security to the end because that ordering was correct for a portfolio piece. It is not correct for a product. Those concerns become entry requirements, not exit polish."),
  body("The roadmap is re-sequenced (\u00a712) to lead with a Product Foundation phase (P0), split into three real sub-phases (\u00a77) so 'P0' does not become an accordion that expands to whatever isn't done yet. Trust & Safety (P1) \u2014 the Critic agent and regression eval harness \u2014 lands immediately after, because the product commitment 'trust is the product' is not honoured by a system that ships without either. Evidence depth, action breadth, memory, and the dashboard follow in their original order."),
  h1("7. P0 \u2014 Product Foundation (three sub-phases)"),
  body("P0 as originally described was six real projects in a trench coat. Split explicitly per docs/product-roadmap.md:"),
  h2("7.1 P0a \u2014 Multi-customer safety floor (8-12 weeks)"),
  body("The minimum a product needs to be safely run for more than one customer. Ship before P0b starts."),
  ...bullets([
    "Real authentication: OIDC login for operators, replacing the stub X-Sentinel-Operator header.",
    "Operator RBAC: which operators can see and decide on which tenants' incidents.",
    "Enforced multi-tenancy: row-level security policies on every table backed by the tenant_id column already present from Phase 1, per-tenant Kubernetes cluster credentials (never shared), per-tenant LLM cost accounting, per-tenant audit logs. 'Enforced' means the answer to 'did tenant A's agent ever see tenant B's data' is defensible.",
    "Per-tenant secret scoping in AWS Secrets Manager.",
  ]),
  h2("7.2 P0b \u2014 Operational floor (6-8 weeks)"),
  body("The minimum operational posture to run Sentinel itself as a production service."),
  ...bullets([
    "In-cluster HA deployment of the Sentinel API+graph runtime (moves it off port-forward and onto a real Deployment with a Service, replicated).",
    "Helm chart for Sentinel itself (so customers running self-hosted can deploy it).",
    "Product self-observability: SLOs for the Sentinel API, alerts on Sentinel's own health, dashboards for the operator.",
    "LLM cost/rate governance: per-tenant token budgets, alerts on anomalous spend, rate limits, hard kill switches, prompt-caching, model-tier selection (cheap for routing, capable for reasoning). Named as a dedicated pre-P0b ADR.",
    "LangSmith or equivalent tracing active in production, not just wired at config level.",
  ]),
  h2("7.3 P0c \u2014 Compliance-adjacent floor (4-6 weeks)"),
  body("The posture needed to survive a security review from a serious enterprise customer."),
  ...bullets([
    "Product-grade credential security for the customer cluster credentials Sentinel holds (rotation, encryption at rest with customer-controlled keys, never logged, never in telemetry).",
    "Full audit trail: every LLM prompt, every tool call, every approval decision, every write against a customer cluster, keyed by tenant and operator, immutable.",
    "Continuous delivery pipeline with promotion gates (regression evals from P1 required to pass).",
    "Documented disaster recovery: RTO/RPO targets, backup/restore drill, playbook for total-outage scenarios.",
  ]),
];

const layer3b = [
  h1("8. Product-shape open questions"),
  body("These questions are honestly open. Each has an ADR deadline named against a phase boundary. The living register is docs/open-questions.md; the four material to the product-shape decision are summarised here:"),
];

const openQRows = [
  ["Customer segment", "Enterprise vs. mid-market vs. developer-tool prosumer. Product looks very different for each; enterprise sales cycles are 6-18 months and require a real GTM motion.", "ADR before P0a ends"],
  ["Deployment model", "Self-hosted-in-customer-cluster (customer runs everything, we ship Helm) vs. SaaS-with-agent-in-customer-cluster (we run the brain, they run a lightweight agent). Security, network, and support implications differ enormously.", "ADR before P0a ends"],
  ["Pricing shape", "Per-cluster, per-node, per-incident, per-token. Affects cost governance (P0b) and multi-tenant accounting (P0a) design.", "ADR before P0b ends"],
  ["GitOps-for-config decision boundary", "When exactly the agent opens a PR (GitOps) versus applies directly (approval-gated write). Different execution model from what Phase 1 built. Must be resolved before P3's GitOps agent lands.", "ADR before P2 ends"],
];

const layer3c = [
  makeTable(["Question", "Why it matters", "Deadline"], [2400, 5850, 1100], openQRows),
  new Paragraph({ spacing: { before: 200 } }),

  h1("9. MCP integrations"),
  body("MCP-first remains the integration principle. Every external system Sentinel talks to goes through an MCP server where one exists; a hand-rolled SDK wrapper is the fallback only when no MCP server is viable. The MCP layer is where least-privilege enforcement lives \u2014 two separate server instances for Kubernetes (read-only and SRE-scoped write) rather than one instance with a client-side flag."),
];

const mcpRows = [
  ["Kubernetes (investigate + remediate)", "containers/kubernetes-mcp-server, deployed twice: k8s-mcp-readonly (--read-only + get/list/watch RBAC) and k8s-mcp-write (SRE-scoped namespaced Role, never ClusterRole).", "Phase 1"],
  ["Metrics + logs + traces + dashboards", "Grafana MCP (official). One server covers Prometheus, Loki, Tempo. Closes the application-runtime blind spot.", "P2"],
  ["Source control + PRs", "GitHub MCP (official). PR-based remediation for config and IaC.", "P3"],
  ["Infrastructure as code", "Terraform MCP (HashiCorp, official). Read-only plan analysis.", "P3"],
  ["Relational + vector data", "Postgres MCP for the Memory agent's episodic and pgvector RAG.", "P4"],
  ["AWS control plane", "AWS MCP Server (AWS-managed). IAM-guardrailed, CloudTrail-audited.", "P3"],
  ["Slack (notifications and slash commands)", "Plain incoming webhook for Phase 1 notification; Slack MCP for interactive approval buttons and /sentinel report in P3.", "Phase 1 \u2192 P3"],
  ["Incident tooling (PagerDuty, Opsgenie, Jira, ServiceNow, Statuspage)", "Per ADR 0005 \u2014 Sentinel-is-the-tool with bidirectional integrations via a dedicated integrations phase.", "P3"],
];

const layer3d = [
  makeTable(["Integration point", "MCP server (or transport)", "Phase"], [3200, 5000, 1150], mcpRows),
  new Paragraph({ spacing: { before: 200 } }),

  h1("10. Data & memory"),
  body("The Postgres data model established in ADR 0004 (as amended across chunks 2, 4, and 5) is stable. Every table carries tenant_id from Phase 1's chunk 1 migration; the outbox event log is the audit trail; per-subscriber delivery tracking gives independent failure modes for downstream consumers; verification checks are structured JSON, not free text. Memory (P4) adds pgvector RAG over runbooks, past incidents, and RCA reports."),
  h2("10.1 Memory tiers"),
];

const memoryRows = [
  ["Working (in-flight incident state)", "LangGraph checkpointer (Postgres/RDS)", "Phase 1"],
  ["Episodic (past incidents)", "Postgres/RDS tables \u2014 the events log itself doubles as episodic", "Phase 1 (via events log) \u2192 P4 (Memory agent queries)"],
  ["Semantic / vector (runbooks, similar-incident retrieval)", "pgvector on RDS + RAG via Postgres MCP", "P4"],
  ["Long-term operational knowledge", "Curated summaries written by the Memory agent after each incident closes", "P4"],
];

const layer3e = [
  makeTable(["Memory type", "Backing technology", "Phase"], [3200, 5000, 1150], memoryRows),
  new Paragraph({ spacing: { before: 200 } }),

  h1("11. Security & approval model"),
  body("The bar Sentinel has to meet is not 'is it secure enough for a demo' \u2014 it is 'is it defensible under a serious security review by an enterprise customer.' Everything from Phase 1 is in place: least privilege by default, RBAC everywhere, KMS-encrypted secrets, IMDSv2, IAM/IRSA. P0c adds the audit trail, credential rotation, and DR posture that make the review defensible."),
  body("Every approval request carries a structured payload: proposed action, reason, expected impact, operational risk score, rollback plan, and structured verification checks (JSON, executable by the verification node without LLM re-interpretation, per ADR 0004 amendment). The approval decision resumes the graph via LangGraph's Command(resume=\u2026) primitive (ADR 0006)."),
];

const roadmapRows = [
  ["Phase 1 (shipped)", "\u2014", "Six-agent core with intelligent remediation, proven live on EKS. Migrations 0001\u20130004. Two \u00a79 items open (see coda)."],
  ["Phase 1 coda", "\u22641 week", "Live Alertmanager rule firing into the webhook; live Slack approval notification. Closes the two open \u00a79 items."],
  ["P0a \u2014 Multi-customer safety floor", "8-12 weeks", "OIDC auth, operator RBAC, enforced multi-tenancy (RLS + per-tenant creds), per-tenant secret scoping."],
  ["P0b \u2014 Operational floor", "6-8 weeks", "In-cluster HA deploy + Helm chart, product self-observability, LLM cost governance, LangSmith active in prod."],
  ["P0c \u2014 Compliance-adjacent floor", "4-6 weeks", "Credential security posture, immutable audit trail, CD with promotion gates, documented DR."],
  ["P1 \u2014 Trust & Safety", "4-6 weeks", "Critic agent, regression eval harness gating releases."],
  ["P2 \u2014 Evidence depth", "6-8 weeks", "Monitoring / Logging / Correlation / RCA agents via Grafana MCP. Closes the application-runtime-failure gap."],
  ["P3 \u2014 Action breadth + integrations", "8-10 weeks", "GitOps agent (GitHub MCP + Terraform MCP), Database agent, AWS MCP, PagerDuty/Opsgenie/Jira/ServiceNow/Statuspage integrations."],
  ["P4 \u2014 Memory", "4-6 weeks", "Memory agent + Postgres MCP + pgvector RAG."],
  ["P5 \u2014 Dashboard", "6-8 weeks", "Operator UI. Real-time incident timeline, agent trace viewer, approval interface."],
  ["P6 \u2014 Scale & GA hardening", "ongoing", "Load/soak, event broker if warranted, multi-cluster, pen-test, compliance."],
];

const layer4 = [
  h1("12. Phased roadmap"),
  body("Durations below are the operational plan of record from docs/product-roadmap.md. They assume 2-3 engineers on the product plus part-time design; a single engineer full-time is roughly half the calendar throughput, one engineer part-time roughly a third. Total P0 span is 18-26 weeks \u2014 worth naming explicitly because 'P0' collapsed into a single bucket has historically hidden this scale."),
  makeTable(["Phase", "Duration", "Ships"], [2400, 1300, 5650], roadmapRows),
  new Paragraph({ spacing: { before: 200 } }),

  h1("13. Risks the plan should be honest about"),
  ...bullets([
    "P0 scope drift. Any one of P0a/b/c is a real sub-project. The three-way split exists to prevent 'we'll do all of P0 before shipping anything.' Ship P0a before starting P0b.",
    "Total P0 duration is 18-26 weeks. That is 4-6 months even in the optimistic case. A single-engineer part-time trajectory is closer to a year. The plan should not pretend otherwise.",
    "Enterprise sales gravity. If the product-segment ADR lands on enterprise (\u00a78), the sales cycle is 6-18 months and the engineering plan needs to serve a design-partner motion before it serves feature breadth.",
    "Application-runtime blind spot. Until P2 lands, Sentinel cannot see the majority of real production incidents (degraded pods that pass their health probes). Flag this in demos; do not let a prospect discover it in a POC.",
    "LLM cost surprise. Without P0b's cost governance, one runaway loop against a customer cluster can burn through a month's LLM budget in a day. Named as a dedicated pre-P0b ADR.",
    "Trust regressions. The Critic agent and regression eval harness (P1) exist because 'trust is the product.' Any pressure to skip either \u2014 from customers wanting speed or from the team wanting to ship \u2014 is trading the product's differentiator for a feature. Hold the line.",
  ]),
  h1("14. Next immediate work"),
  body("The Phase 1 coda (\u00a712) followed by P0a design. The P0a design starts with the auth + multi-tenancy ADR, since RLS across every table is easier to design once than retrofit twice, and the per-row tenant_id baked in during Phase 1 makes it a bounded change rather than a rewrite. ADR 0014 currently underdescribes the P0 split relative to the roadmap and open-questions files; that ADR should be extended to reflect the three-sub-phase structure before P0a opens."),
];

const doc = new Document({
  numbering: {
    config: [{
      reference: "bullets",
      levels: [{ level: 0, format: LevelFormat.BULLET, text: "\u2022", alignment: AlignmentType.LEFT,
        style: { paragraph: { indent: { left: 720, hanging: 360 } } } }],
    }],
  },
  features: { updateFields: true },
  sections: [
    {
      properties: {
        page: {
          size: { width: convertInchesToTwip(8.5), height: convertInchesToTwip(11) },
          margin: { top: 1440, bottom: 1440, left: 1440, right: 1440 },
        },
      },
      children: [...coverChildren, ...layer1],
    },
    diagramSection,
    {
      properties: {
        page: {
          size: { width: convertInchesToTwip(8.5), height: convertInchesToTwip(11) },
          margin: { top: 1440, bottom: 1440, left: 1440, right: 1440 },
        },
      },
      children: [...layer2a, ...layer2b, ...layer3a, ...layer3b, ...layer3c, ...layer3d, ...layer3e, ...layer4],
    },
  ],
});

Packer.toBuffer(doc).then((buffer) => {
  fs.writeFileSync("/home/claude/Project_Sentinel_Architecture.docx", buffer);
  console.log("done");
});
