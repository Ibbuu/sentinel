"""Kubernetes investigation node (design §4.3).

Runs a ``create_react_agent`` tool loop over the **read-only** MCP tools
(ADR 0001 amendment). Each tool call is recorded as one ``evidence`` row +
``EvidenceCollected`` event by an :class:`_EvidenceRecorder` callback — the
honest way to satisfy "every tool call and its result is persisted before
returning", independent of how the ReAct loop is structured internally.
Failed tool calls are recorded too, with an ``error`` payload.

The recorder keys on the callback ``run_id`` (captured at ``on_tool_start``)
so a name/input is always available at ``on_tool_end``/``on_tool_error`` even
if a LangChain minor version stops passing them there.
"""

import warnings
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langgraph.prebuilt import ToolNode, create_react_agent

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.context import incident_focus, incident_namespace
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import EvidenceRef, IncidentState


def _content_of(output: Any) -> Any:
    """A JSON-serializable view of a tool result (usually a ToolMessage)."""
    content = getattr(output, "content", output)
    if isinstance(content, str | int | float | bool) or content is None:
        return content
    return str(content)


class _EvidenceRecorder(AsyncCallbackHandler):
    def __init__(self, deps: ReadOnlyNodeDeps, incident_id: UUID, correlation_id: UUID) -> None:
        self._deps = deps
        self._incident_id = incident_id
        self._correlation_id = correlation_id
        self._pending: dict[str, tuple[str, str]] = {}
        self.evidence: list[EvidenceRef] = []

    async def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name") or "unknown"
        self._pending[str(run_id)] = (name, input_str)

    async def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        name, input_str = self._pending.pop(str(run_id), (kwargs.get("name") or "unknown", ""))
        # With handle_tool_errors=True a tool failure normally arrives at
        # on_tool_error; the status check is defence against a future version
        # routing caught errors here as an error-status ToolMessage instead.
        if getattr(output, "status", None) == "error":
            await self._record(name, {"input": input_str, "error": _content_of(output)})
        else:
            await self._record(name, {"input": input_str, "output": _content_of(output)})

    async def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        name, input_str = self._pending.pop(str(run_id), (kwargs.get("name") or "unknown", ""))
        await self._record(name, {"input": input_str, "error": str(error)})

    async def _record(self, tool_name: str, payload: dict[str, Any]) -> None:
        async with tenant_scoped(self._deps.session_factory, self._deps.tenant_id) as (
            session,
            repo,
        ):
            row = await repo.add_evidence(
                incident_id=self._incident_id,
                source="kubernetes",
                tool_name=tool_name,
                payload=payload,
            )
            evidence_id = row.id
            event = build_event(
                EventType.EVIDENCE_COLLECTED,
                tenant_id=self._deps.tenant_id,
                correlation_id=self._correlation_id,
                aggregate_type="evidence",
                aggregate_id=evidence_id,
                payload={
                    "evidence_id": str(evidence_id),
                    "incident_id": str(self._incident_id),
                    "source": "kubernetes",
                    "tool_name": tool_name,
                },
                actor="kubernetes-agent",
            )
            await emit(session, event, self._deps.registry)
        self.evidence.append(
            EvidenceRef(evidence_id=evidence_id, source="kubernetes", tool_name=tool_name)
        )


def _brief(state: IncidentState) -> str:
    plan = state.get("plan")
    steps = plan.steps if plan is not None else []
    trigger = state["trigger"]
    lines = "\n".join(f"- {step}" for step in steps)
    namespace = incident_namespace(trigger)
    scope = (
        f"Scope every tool call to namespace '{namespace}' and the resource named "
        "in the incident — do not survey other namespaces.\n"
        if namespace
        else ""
    )
    return (
        f"Investigate this incident as an SRE — gather everything needed to "
        f"determine the ROOT CAUSE and to fix it. It concerns: {incident_focus(trigger)}.\n"
        f"{scope}"
        f"Investigation plan:\n{lines}\n"
        "Work methodically:\n"
        "1. Call pods_list_in_namespace to find the exact failing pod's FULL name "
        "(the incident names a service by its short name, but the pod has a "
        "generated suffix, e.g. 'cartservice-788d5d6d5d-6hdhc'). Refer to pods "
        "only by their full name.\n"
        "2. Inspect that pod thoroughly: pods_get (its full spec AND status — the "
        "waiting/terminated reason such as CrashLoopBackOff/OOMKilled/"
        "ImagePullBackOff, exit code, restart count, and the container resource "
        "requests/limits), events_list (scheduling, image-pull, OOM, probe "
        "events), and pods_log (the current and, if it has restarted, the "
        "previous container's logs).\n"
        "3. Fetch the OWNING workload's manifest so a spec-level fix is possible: "
        'resources_get {"apiVersion": "apps/v1", "kind": "Deployment", "name": '
        '"<service short name>", "namespace": "<namespace>"}. The remediation may '
        "need to patch this (raise a memory/cpu limit, correct an image, fix a "
        "probe), so its current spec must be in the evidence.\n"
        "4. If the pod is Running but its LOGS show errors reaching another "
        "service (connection refused/timeout to a dependency), the ROOT CAUSE may "
        "be that OTHER service — investigate it too (list its pods, get its "
        "deployment) and identify what is actually broken. If events mention "
        "quota, scheduling, or a NetworkPolicy, list those resources "
        "(resources_list for resourcequotas / networkpolicies) to find the real "
        "cause. Do not stop at the symptom.\n"
        "Then summarize the precise root cause, naming the exact resource "
        "(pod/deployment/service/etc.) and namespace that must change."
    )


async def kubernetes(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    tools = await deps.k8s_readonly.get_tools()
    limiter = deps.llm_rate_limiter
    with warnings.catch_warnings():
        # create_react_agent is deprecated in LangGraph V1 (moves to
        # langchain.agents.create_agent in V2); it still works on our pin.
        warnings.simplefilter("ignore")
        # handle_tool_errors=True so one failed MCP call is recorded as
        # evidence (via on_tool_error) without aborting the whole investigation.
        if limiter is None:
            agent = create_react_agent(
                deps.model_for("kubernetes"), ToolNode(tools, handle_tool_errors=True)
            )
        else:
            bound_model = deps.model_for("kubernetes").bind_tools(tools)

            async def invoke(messages: LanguageModelInput, config: RunnableConfig) -> BaseMessage:
                return await limiter.invoke(bound_model, messages, config)

            def resolve_model(
                _state: Any, _runtime: Any
            ) -> Runnable[LanguageModelInput, BaseMessage]:
                return RunnableLambda(invoke)

            agent = create_react_agent(resolve_model, ToolNode(tools, handle_tool_errors=True))

    recorder = _EvidenceRecorder(deps, state["incident_id"], state["correlation_id"])
    result = await agent.ainvoke(
        {"messages": [HumanMessage(_brief(state))]},
        config={"callbacks": [recorder]},
    )
    return {"evidence": recorder.evidence, "messages": result["messages"]}
