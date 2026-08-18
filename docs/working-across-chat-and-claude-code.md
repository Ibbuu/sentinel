# Working across chat and Claude Code

The build happens in two places, and this doc is the map between them.

## The mental model

**This chat is the architect surface.** Design decisions, roadmap changes,
ADRs, diagrams, the architecture document. Slow, careful, one decision at
a time. The output of a chat session is usually a committed ADR, an
updated design doc, or a decision recorded in `CLAUDE.md`.

**Claude Code is the implementation surface.** Reads and writes files in
your actual repo, runs tests, runs `terraform plan`, commits to git. Fast,
tactical, many small changes per session. The output of a Claude Code
session is code, tests, and commits.

Same Claude, different working environment. You use them in tandem.

## One-time setup

1. **Get the repo onto disk and into git.**
   ```bash
   unzip project-sentinel.zip -d project-sentinel
   cd project-sentinel
   git init && git add . && git commit -m "Initial import from architecture design"
   # then push to GitHub (or your host of choice)
   ```

2. **Install Claude Code.**
   ```bash
   npm install -g @anthropic-ai/claude-code
   ```

3. **Install local dev deps once.**
   ```bash
   cd agents
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   pip install ruff mypy pytest pre-commit
   cd ..
   pre-commit install
   ```

4. **Start Claude Code in the repo root.**
   ```bash
   cd project-sentinel
   claude
   ```

   It picks up `CLAUDE.md` automatically. First thing you can ask it, to
   confirm everything's wired up: *"Run the full quality gate and tell me
   what you see."*

## The correlation workflow

### When to bring something back to chat

- A significant design decision (new agent, new integration, changing an
  event, changing the memory model, altering the security posture).
- Anything that would contradict an existing ADR.
- A change to the roadmap or the estimate.
- A change to the architecture document itself — the `.docx` is generated
  from a build script, not hand-edited.
- You're stuck on a debugging problem and want a second read.
- **Drift trigger:** if chat has been generating *file contents* rather than
  *instructions* (ADR text drafted in chat, docx regenerations, phase docs),
  that is now recognized as a drift signal. Chat should read the current repo
  state (via paste) before writing, and its output should mostly be
  instructions for Claude Code to apply — not files.

The output of a chat session is usually a new ADR, an updated `CLAUDE.md`,
or a regenerated architecture doc — files you then commit from Claude
Code (or from the terminal) so the next Claude Code session has them.

### When to stay in Claude Code

- Writing code, tests, or manifests to implement something already agreed.
- Refactoring, renaming, moving files.
- Running the quality gate, fixing lint/type/test errors.
- Running `terraform plan`, reviewing the diff, iterating on Terraform.
- Small local decisions (variable names, error message wording, whether a
  helper function should be private).
- Investigating a real failure with real logs.

### When Claude Code says "I need to check"

Claude Code will sometimes hit a question it can't resolve from
`CLAUDE.md`, the ADRs, and the code. Common shapes:

- *"Two reasonable approaches — which do you want?"* → bring it to chat,
  we decide, I write the ADR, you commit it, Claude Code proceeds.
- *"This would contradict ADR 0002 — confirm?"* → almost always the right
  answer is no; if yes, we supersede the ADR in chat first.
- *"This is out of scope for Phase 1 — defer or expand scope?"* → chat
  decision.

Never let Claude Code silently expand scope, silently overrule an ADR, or
silently make architectural decisions. The whole point of the split is
that those go through the deliberate surface.

## What Claude Code should not do without asking

`CLAUDE.md` already lists these, but worth repeating:

- Never `terraform apply` unless the current chat conversation asked for
  it. `plan` is fine, `validate` is fine, `apply` is real money and real
  infrastructure.
- Never weaken security defaults (public API endpoint, single NAT,
  `0.0.0.0/0` in an allowlist, disabling Pod Security Admission).
- Never commit `terraform.tfvars` (real CIDRs, real account IDs).
- Never disable a quality-gate check to make a commit pass. If a check is
  wrong, that's a chat conversation.

## When docs need regenerating

The architecture doc (`docs/Project_Sentinel_Architecture.docx`) and the
diagram (`docs/sentinel_architecture.png`) are produced from scripts, not
hand-edited. When they need to change:

1. Raise it here in chat.
2. I regenerate the doc and diagram.
3. You drop the new files into `docs/` and commit them from Claude Code.

This keeps the design surface out of the implementation surface's
critical path — Claude Code should never have to render a docx or a
Graphviz diagram to make progress.

## A concrete example round-trip

*Realistic Phase 1 scenario:*

1. **Claude Code** finishes wiring the Kubernetes MCP server into the
   real Kubernetes agent and asks: *"The MCP server exposes ~40 tools.
   Should the agent see all of them, or a curated subset?"*
2. **Chat:** we discuss, land on a curated subset with a documented
   reason. I write ADR 0003 — *Kubernetes MCP tool surface*.
3. **You**: commit the ADR from Claude Code (or the terminal).
4. **Claude Code** in the next session sees ADR 0003, filters the tool
   list accordingly, writes the tests, commits.

That's the loop.
