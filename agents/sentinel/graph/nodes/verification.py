"""Verification node (design §4.6, ADR 0004 §Amendment).

Runs exactly the structured checks stored in the approval's ``verification``
JSONB — no more, no less. Each check names a read-only MCP tool and an
assertion; the node calls the tool, evaluates the assertion against its
return value, and records one entry per check in ``verifications.checks_run``.
A tool that errors becomes a failed check, not an exception (partial
verification beats an aborted run). All assertions pass →
``VerificationSucceeded``; otherwise ``VerificationFailed``.
"""

import asyncio
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool

from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.checks import VerificationCheck, evaluate_assertion
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import IncidentState, VerificationResult

#: Verifying *recovery* must distinguish a genuinely healthy service from a
#: CrashLoopBackOff one — which is briefly "Running" in the moments between
#: crashes. A single point-in-time check (or retry-until-first-pass) would catch
#: that blip and falsely report success, so we require the checks to pass on
#: several CONSECUTIVE polls: a flapping/crashlooping pod never accumulates them,
#: while a stably-recovered pod does. The poll also gives a just-deleted pod's
#: replacement time to come up before the streak can start (ADR 0012).
_VERIFY_STABLE_PASSES = 3
_VERIFY_MAX_POLLS = 8
_VERIFY_INTERVAL_SECONDS = 3.0


def _as_text(output: Any) -> Any:
    """The Kubernetes MCP tools return content as a list of ``{'type': 'text',
    'text': ...}`` blocks (a plain-text table), not JSON. Flatten it to the text
    so a single-token assertion path matches the whole output; leave already-flat
    values (str/dict) untouched (ADR 0012)."""
    if isinstance(output, list):
        return "\n".join(
            str(block.get("text", block)) if isinstance(block, dict) else str(block)
            for block in output
        )
    return output


async def _load_checks(deps: ReadOnlyNodeDeps, approval_id: UUID) -> list[VerificationCheck]:
    async with deps.session_factory() as session:
        repo = TenantScopedRepository(session, deps.tenant_id)
        approval = await repo.get_approval(approval_id)
        raw: dict[str, Any] = approval.verification if approval is not None else {"checks": []}
    return [VerificationCheck.model_validate(c) for c in raw.get("checks", [])]


async def _run_checks(
    checks: list[VerificationCheck], tools: dict[str, BaseTool]
) -> tuple[bool, list[dict[str, Any]]]:
    results: list[dict[str, Any]] = []
    all_passed = True
    for check in checks:
        tool = tools.get(check.tool)
        if tool is None:
            passed, detail = False, f"no read-only tool named {check.tool!r}"
        else:
            try:
                raw = await tool.ainvoke(check.args)
                output = _as_text(getattr(raw, "content", raw))
                passed = evaluate_assertion(check.assertion, output)
                detail = str(output)[:2000]
            except Exception as exc:  # noqa: BLE001 — a check that errors simply fails
                passed, detail = False, f"error: {exc}"
        all_passed = all_passed and passed
        results.append(
            {"tool": check.tool, "assertion": check.assertion, "passed": passed, "output": detail}
        )
    return all_passed, results


async def verification(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    approval = state["approval"]
    remediation = state["remediation_result"]
    assert approval is not None and remediation is not None

    checks = await _load_checks(deps, approval.approval_id)
    tools = {t.name: t for t in await deps.k8s_readonly.get_tools()}

    consecutive = 0
    results: list[dict[str, Any]] = []
    for poll in range(_VERIFY_MAX_POLLS):
        all_passed, results = await _run_checks(checks, tools)
        consecutive = consecutive + 1 if all_passed else 0
        if not checks or consecutive >= _VERIFY_STABLE_PASSES:
            break
        if poll < _VERIFY_MAX_POLLS - 1:
            await asyncio.sleep(_VERIFY_INTERVAL_SECONDS)

    # A crashlooping pod flaps in and out of "Running", so it never reaches the
    # consecutive-pass streak; only a stably-recovered service does.
    outcome = "succeeded" if (checks and consecutive >= _VERIFY_STABLE_PASSES) else "failed"

    async with deps.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, deps.tenant_id)
        row = await repo.add_verification(
            incident_id=incident_id,
            remediation_id=remediation.remediation_id,
            outcome=outcome,
            checks_run={"checks": results},
        )
        verification_id = row.id
        await emit(
            session,
            build_event(
                EventType.VERIFICATION_SUCCEEDED
                if outcome == "succeeded"
                else EventType.VERIFICATION_FAILED,
                tenant_id=deps.tenant_id,
                correlation_id=state["correlation_id"],
                aggregate_type="verification",
                aggregate_id=verification_id,
                payload={"verification_id": str(verification_id), "incident_id": str(incident_id)},
                actor="verification-agent",
            ),
            deps.registry,
        )

    return {
        "verification_result": VerificationResult(verification_id=verification_id, outcome=outcome)
    }
