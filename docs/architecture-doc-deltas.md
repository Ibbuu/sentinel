# Architecture-doc deltas — to fold into `Project_Sentinel_Architecture.docx`

The master architecture `.docx` is a generated living reference; per repo
convention it is not edited from Claude Code. This file lists the precise,
accepted deltas between that doc and what Phase 1 actually built, so you can
fold them into the next regeneration. Each is already captured in an ADR.

## 0. Product pivot — supersedes the "portfolio/demo" framing (ADR 0014)
- **Doc says (§1 Guiding Principles, §11 Roadmap, §12 Open Questions):** framed
  as a portfolio/learning build ("avoid infrastructure that doesn't serve the
  learning objective or the demo"); multi-tenancy, auth, and hardening deferred
  to the end / "only needed if a real SaaS product becomes the goal."
- **Now:** this is a **sellable product**. The North Star (`docs/NORTH_STAR.md`)
  is the guiding statement; the roadmap is **re-sequenced for launch**
  (`docs/product-roadmap.md`) with auth, multi-tenancy, credential security, and
  HA pulled into a **P0 Product Foundation** phase ahead of feature depth.
- **Suggested edit:** replace the demo-oriented guiding principle and the §11
  portfolio phase table with the North Star + the P0–P6 product sequencing;
  move multi-tenancy/auth out of §12 "Open Questions" into P0 requirements.

## 1. Default LLM provider: OpenAI, not Claude (ADR 0010)
- **Doc says (§2):** "Claude (Anthropic API) as the default model for every
  agent node."
- **As built:** the provider is config-selectable (`SENTINEL_LLM_PROVIDER`,
  Anthropic **or** OpenAI); the running default is **OpenAI (gpt-4o)** because
  the Anthropic account billing was blocked. Nodes depend only on a generic
  `BaseChatModel`. **Accepted** (you chose to keep OpenAI as default).
- **Suggested edit:** reword §2 to "config-selectable provider; default Claude,
  currently running on OpenAI (ADR 0010)."

## 2. Leaf-agent sub-loop: `create_react_agent`, not the Claude Agent SDK
- **Doc says (§2):** leaf agents (Kubernetes, Logging) "wrap that sub-loop in
  the Claude Agent SDK."
- **As built:** the Kubernetes node uses LangGraph's `create_react_agent`
  (ADR 0001 amendment) — provider-agnostic, which also serves delta #1.
- **Suggested edit:** §2 leaf-autonomy line → "LangGraph `create_react_agent`
  (provider-agnostic)."

## 3. Remediation advanced beyond the Phase-1 skeleton (ADRs 0011–0013)
- **Doc says (roster, §11):** Phase-1 Kubernetes agent "restarts/scales with
  approval"; walking skeleton, one fault, one remediation.
- **As built:** the risk node **diagnoses the root cause and either applies the
  appropriate fix from the full write toolset (delete / scale / SSA-patch a
  manifest / create a resource) or recommends a human fix**; a **capped
  3-attempt loop**; new terminal statuses **`escalated`** and **`resolved`**;
  grounded, honest verification; resilience (terminal-error handling, orphan
  reconciliation, LLM retries). This is Phase-2/3-grade capability delivered
  during Phase 1.
- **Suggested edit:** note in the roster/roadmap that intelligent remediation
  (diagnose → remediate-or-recommend, capped loop) was pulled forward into
  Phase 1 (ADRs 0012–0013); the Correlation/RCA-ranking/Critic agents that
  formalize this remain Phases 2–3.

## 4. Write RBAC broadened to SRE scope (ADR 0013)
- **Doc says (§3, §9):** "scoped write mode behind RBAC," least privilege —
  originally pods (delete) + deployments (patch/scale).
- **As built:** a **namespaced** Role in `online-boutique` (never a ClusterRole)
  covering the resources an SRE remediates — services, configmaps, secrets,
  PVCs, resourcequotas, statefulsets/daemonsets/replicasets, networkpolicies,
  ingresses, HPAs, PDBs. Verified it **cannot** touch nodes/cluster-scoped
  resources. Human approval still gates every write. **Accepted.**
- **Suggested edit:** §9 → "namespace-scoped SRE remediation RBAC + approval
  gate (ADR 0013); no node/cluster-scoped write."

## 5. Terminal-status vocabulary
- **Add:** `escalated` (diagnosed + recommendation, not auto-fixable or attempts
  exhausted) and `resolved` (already healthy) alongside `closed` /
  `failed_awaiting_human` / `failed`.

## 6. Memory: unchanged — still Phase 4
- An interim episodic `incident_memory` table was built during Phase 1 and then
  **removed**, precisely so memory is built the doc's way in **Phase 4** (Memory
  agent + Postgres MCP server + pgvector + RAG). **No delta** to §8/§11 — this
  note just records that we did not drift here.

## 7. Honest capability boundary (ADR 0013)
- The system resolves **pod-state** failures. **Application-runtime** failures
  (a pod Running but degraded) need metrics/logs/traces — the **Phase-2
  Monitoring/Logging agents**, not pod state. **Node/cluster** issues are
  correctly escalated. Worth stating explicitly in §6/§11 so it is not mistaken
  for a Phase-1 gap.

## 8. Phase-1 status
- Core walking-skeleton chain: **done, proven live.** Open to satisfy §9 to the
  letter: a **live Alertmanager rule** firing into the webhook, and a **live
  Slack** approval notification (both currently synthetic/unexercised).

## New ADRs produced during Phase 1 (add to the decision log / §12)
- **0010** Config-selectable LLM provider (Anthropic | OpenAI)
- **0011** Agent grounding: evidence content, context anchoring, quality eval
- **0012** Production hardening from live acceptance + fault-injection testing
- **0013** Intelligent remediation: diagnose, remediate-or-recommend, capped loop
