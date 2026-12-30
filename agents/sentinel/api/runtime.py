"""The in-process graph runtime the API hosts (ADR 0006 §2).

:class:`IncidentRuntime` wraps the compiled incident graph and is the only
thing the routes touch to *do* work: ingest an alert/report (which starts a
run) and decide an approval (which resumes one). Graph runs are scheduled as
background tasks so a webhook or a ``decide`` returns immediately while the
run proceeds to the next ``interrupt()`` or to completion (design §4.4,
ADR 0006 — the resume runs async, the endpoint returns 202).

:func:`build_runtime` is the production assembly (real model, real MCP
clients, ``AsyncPostgresSaver``, the Slack subscriber, the outbox relay loop,
the startup resume-scan). Tests build an :class:`IncidentRuntime` directly
with fakes + an ``InMemorySaver`` — the "no-LLM mode" of ADR 0006.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.config import Settings
from sentinel.db.repository import tenant_scoped
from sentinel.egress.slack import EVENT_TYPES, SUBSCRIBER_NAME, SlackEgressAdapter
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.state import IncidentState, TriggerRef, new_incident_state
from sentinel.ingesters.alertmanager import AlertmanagerIngester
from sentinel.ingesters.manual import ManualIngester
from sentinel.ingesters.service import IngestResult, IngestService
from sentinel.llm_accounting import LLMUsageRecorder
from sentinel.log import get_logger
from sentinel.metrics import RuntimeMetrics
from sentinel.tracing import MetadataTracer, RunOutcome, RunRecord, build_metadata_tracer

log = logging.getLogger(__name__)
accounting_log = get_logger(__name__)

#: Statuses from which an incident never moves again — a failed background run
#: must not overwrite one of these.
_TERMINAL_STATUSES = frozenset({"closed", "failed", "failed_awaiting_human", "rejected"})


class ApprovalNotFound(Exception):
    """No approval with that id for this tenant."""


class ApprovalAlreadyDecided(Exception):
    """The approval already has a decision — resuming again would double-run."""


class ApprovalResumeNotReviewable(Exception):
    """The approval is not awaiting an admin's resume confirmation."""


class _DecisionCommand(BaseModel):
    decision: Literal["approved", "rejected"]
    decided_by: str
    notes: str | None


class IncidentRuntime:
    def __init__(
        self,
        *,
        graph: CompiledStateGraph[IncidentState, Any, Any, Any],
        session_factory: async_sessionmaker[AsyncSession],
        registry: SubscriberRegistry,
        tenant_id: UUID,
        identity_labels: list[str],
    ) -> None:
        self._graph = graph
        self._session_factory = session_factory
        self._registry = registry
        self._tenant_id = tenant_id
        self._alertmanager = AlertmanagerIngester(identity_labels)
        self._manual = ManualIngester()
        self._ingest = IngestService(
            session_factory=session_factory,
            registry=registry,
            tenant_id=tenant_id,
            start_run=self._start_run,
        )
        self._tasks: set[asyncio.Task[None]] = set()
        self._active_incidents: set[UUID] = set()
        self._serving = True
        self._dispatch_enabled = True
        self._requests: set[asyncio.Task[Any]] = set()
        self.metrics = RuntimeMetrics()
        self.tracer: MetadataTracer | None = None
        self.llm_recorder: LLMUsageRecorder | None = None

    @property
    def serving(self) -> bool:
        return self._serving

    def set_serving(self, serving: bool) -> None:
        self._serving = serving
        if not serving:
            self._dispatch_enabled = False
            for task in self._requests:
                task.cancel()

    def admit_request(self) -> bool:
        task = asyncio.current_task()
        if not self._serving or task is None:
            return False
        self._requests.add(task)
        return True

    def release_request(self) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._requests.discard(task)

    async def drain_requests(self) -> None:
        if self._requests:
            await asyncio.gather(*list(self._requests), return_exceptions=True)

    def configure_leader(
        self,
        graph: CompiledStateGraph[IncidentState, Any, Any, Any],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if self._serving or self._tasks:
            raise RuntimeError("cannot replace an active runtime")
        self._graph = graph
        self._session_factory = session_factory
        self._ingest = IngestService(
            session_factory=session_factory,
            registry=self._registry,
            tenant_id=self._tenant_id,
            start_run=self._start_run,
        )
        self._dispatch_enabled = True

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    @property
    def registry(self) -> SubscriberRegistry:
        return self._registry

    def _thread_config(self, incident_id: UUID) -> RunnableConfig:
        # A generous recursion limit: the remediation loop (up to 3 attempts, each
        # re-investigating) visits many nodes, well past LangGraph's default 25.
        config: RunnableConfig = {
            "configurable": {"thread_id": f"{self._tenant_id}:{incident_id}"},
            "recursion_limit": 60,
        }
        if self.llm_recorder is not None:
            config["callbacks"] = [self.llm_recorder]
        return config

    def _spawn(self, incident_id: UUID, coro: Any) -> None:
        self._active_incidents.add(incident_id)
        task: asyncio.Task[None] = asyncio.create_task(self._guard(incident_id, coro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _task: self._active_incidents.discard(incident_id))

    async def _guard(self, incident_id: UUID, coro: Any) -> None:
        started = time.monotonic()
        started_at = datetime.now(UTC)
        outcome: RunOutcome = "completed"
        self.metrics.graph_runs_started.inc()
        self.metrics.graph_runs_active.inc()
        try:
            with tracing_context(enabled=False):
                await coro
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:  # noqa: BLE001 — a background run must not crash the loop
            outcome = "failed"
            self.metrics.graph_run_failures.inc()
            log.exception("graph.run_failed")
            # A node raised (MCP outage, exhausted LLM retries, a bug). Without
            # this the incident would sit at 'open' forever, invisible to the
            # operator. Drive it to a terminal 'failed' state instead — unless it
            # is legitimately paused awaiting a human (a pending approval), which
            # the resume flow still owns.
            await self._mark_failed(incident_id)
        finally:
            self.metrics.graph_runs_active.dec()
            self.metrics.graph_run_duration.labels(outcome=outcome).observe(
                time.monotonic() - started
            )
            if self.tracer is not None:
                self.tracer.record(
                    RunRecord(start=started_at, end=datetime.now(UTC), outcome=outcome)
                )

    async def _mark_failed(self, incident_id: UUID) -> None:
        try:
            async with tenant_scoped(self._session_factory, self._tenant_id) as (session, repo):
                incident = await repo.get_incident(incident_id)
                if (
                    incident is None
                    or incident.status in _TERMINAL_STATUSES
                    or incident.closed_at is not None
                ):
                    return
                if await repo.pending_approval(incident_id) is not None:
                    return  # awaiting a human — resumeable, not failed
                await emit(
                    session,
                    build_event(
                        EventType.INCIDENT_CLOSED,
                        tenant_id=self._tenant_id,
                        correlation_id=incident.correlation_id,
                        aggregate_type="incident",
                        aggregate_id=incident_id,
                        payload={"incident_id": str(incident_id), "status": "failed"},
                        actor="runtime",
                    ),
                    self._registry,
                )
                await repo.close_incident(incident_id, status="failed")
        except Exception:  # noqa: BLE001 — best-effort; never mask the original error
            log.exception("graph.mark_failed_failed")

    async def _start_run(self, incident_id: UUID, state: IncidentState) -> None:
        if not self._dispatch_enabled:
            return
        async with tenant_scoped(self._session_factory, self._tenant_id) as (_session, repo):
            claimed = await repo.claim_incident_start(incident_id)
        if not claimed or not self._dispatch_enabled:
            return
        self._spawn(incident_id, self._graph.ainvoke(state, self._thread_config(incident_id)))

    async def recover_queued_starts(self) -> None:
        """Dispatch starts committed before their original scheduler ran."""
        async with tenant_scoped(self._session_factory, self._tenant_id) as (_session, repo):
            incidents = await repo.queued_incident_starts()
            states = []
            for incident in incidents:
                kind: Literal["alert", "manual"] = (
                    "manual" if incident.alert_source == "manual" else "alert"
                )
                states.append(
                    (
                        incident.id,
                        new_incident_state(
                            tenant_id=self._tenant_id,
                            incident_id=incident.id,
                            correlation_id=incident.correlation_id,
                            trigger=TriggerRef(kind=kind, payload=incident.alert_payload),
                        ),
                    )
                )
        for incident_id, state in states:
            await self._start_run(incident_id, state)

    async def run_start_dispatcher(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.recover_queued_starts()
            except Exception:  # noqa: BLE001 — retry transient dispatcher errors
                log.exception("graph.start_dispatch_failed")
            try:
                await self.dispatch_queued_approvals()
            except Exception:  # noqa: BLE001 — retry transient dispatcher errors
                log.exception("graph.approval_dispatch_failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=2)

    async def ingest_alertmanager(self, alerts: list[dict[str, Any]]) -> list[IngestResult]:
        """Ingest each firing alert in a webhook; skip resolved ones."""
        results: list[IngestResult] = []
        for alert in alerts:
            if alert.get("status") == "resolved":
                continue
            results.append(await self._ingest.ingest(self._alertmanager.parse(alert)))
        return results

    async def ingest_manual(self, payload: dict[str, Any]) -> IngestResult:
        return await self._ingest.ingest(self._manual.parse(payload))

    async def decide(
        self,
        approval_id: UUID,
        *,
        decision: Literal["approved", "rejected"],
        decided_by: str,
        notes: str | None,
    ) -> UUID:
        """Durably submit one decision; resume once its interrupt is checkpointed."""
        command = _DecisionCommand(decision=decision, decided_by=decided_by, notes=notes)
        async with tenant_scoped(self._session_factory, self._tenant_id) as (session, repo):
            incident_id = await repo.submit_approval_decision(
                approval_id, decision=command.decision, decided_by=decided_by, notes=notes
            )
            if incident_id is None:
                if await repo.get_approval(approval_id) is None:
                    raise ApprovalNotFound(str(approval_id))
                raise ApprovalAlreadyDecided(str(approval_id))
            incident = await repo.get_incident(incident_id)
            if incident is None:
                raise RuntimeError("approval references missing incident")
            await emit(
                session,
                build_event(
                    EventType.APPROVAL_DECISION_SUBMITTED,
                    tenant_id=self._tenant_id,
                    correlation_id=incident.correlation_id,
                    aggregate_type="approval",
                    aggregate_id=approval_id,
                    payload={
                        "approval_id": approval_id,
                        "incident_id": incident_id,
                        "decision": decision,
                        "notes": notes,
                    },
                    actor=decided_by,
                ),
                self._registry,
            )
        await self._try_dispatch_approvals()
        return incident_id

    async def confirm_approval_resume(
        self, approval_id: UUID, *, confirmed_by: str, justification: str
    ) -> UUID:
        if not justification.strip():
            raise ValueError("resume confirmation requires a justification")
        async with tenant_scoped(self._session_factory, self._tenant_id) as (session, repo):
            incident_id = await repo.confirm_approval_resume(
                approval_id, confirmed_by=confirmed_by, justification=justification
            )
            if incident_id is None:
                if await repo.get_approval(approval_id) is None:
                    raise ApprovalNotFound(str(approval_id))
                raise ApprovalResumeNotReviewable(str(approval_id))
            incident = await repo.get_incident(incident_id)
            if incident is None:
                raise RuntimeError("approval references missing incident")
            await emit(
                session,
                build_event(
                    EventType.APPROVAL_RESUME_CONFIRMED,
                    tenant_id=self._tenant_id,
                    correlation_id=incident.correlation_id,
                    aggregate_type="approval",
                    aggregate_id=approval_id,
                    payload={
                        "approval_id": approval_id,
                        "incident_id": incident_id,
                        "justification": justification,
                    },
                    actor=confirmed_by,
                ),
                self._registry,
            )
        await self._try_dispatch_approvals()
        return incident_id

    async def _try_dispatch_approvals(self) -> None:
        try:
            await self.dispatch_queued_approvals()
        except Exception:  # noqa: BLE001 — accepted decision remains queued for retry
            log.exception("graph.approval_dispatch_failed")

    async def dispatch_queued_approvals(self) -> None:
        if not self._dispatch_enabled:
            return
        async with tenant_scoped(self._session_factory, self._tenant_id) as (_session, repo):
            approvals = await repo.queued_approval_resumes()
            queued = [
                (approval.id, approval.incident_id, approval.decision_request)
                for approval in approvals
            ]
        for approval_id, incident_id, request in queued:
            if not self._dispatch_enabled:
                return
            try:
                command = _DecisionCommand.model_validate(request)
            except ValidationError:
                log.exception(
                    "graph.invalid_approval_decision", extra={"approval_id": str(approval_id)}
                )
                continue
            if incident_id in self._active_incidents:
                continue
            config = self._thread_config(incident_id)
            with tracing_context(enabled=False):
                snapshot = await self._graph.aget_state(config)
            matching = any(
                isinstance(interrupt.value, dict)
                and interrupt.value.get("approval_id") == str(approval_id)
                for task in snapshot.tasks
                for interrupt in task.interrupts
            )
            if not matching or incident_id in self._active_incidents:
                continue
            async with tenant_scoped(self._session_factory, self._tenant_id) as (_session, repo):
                claimed = await repo.claim_approval_resume(approval_id)
            if claimed and self._dispatch_enabled:
                self._spawn(
                    incident_id,
                    self._graph.ainvoke(Command(resume=command.model_dump()), config),
                )

    async def wait_idle(self) -> None:
        """Await all in-flight background runs. For tests that need the graph
        to reach its next pause/completion deterministically rather than
        sleeping."""
        while self._tasks:
            tasks = set(self._tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks.difference_update(tasks)

    async def aclose(self) -> None:
        tasks = set(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.difference_update(tasks)


def build_registry(settings: Settings) -> SubscriberRegistry:
    """Wire the Phase 1 subscribers. Slack is notification-only and only
    registered when a webhook is configured (ADR 0005/0007)."""
    registry = SubscriberRegistry()
    if settings.slack_webhook_url:
        registry.register(
            SUBSCRIBER_NAME,
            event_types=EVENT_TYPES,
            handler=SlackEgressAdapter(settings.slack_webhook_url),
        )
    return registry


@contextlib.asynccontextmanager
async def build_runtime(settings: Settings) -> AsyncIterator[IncidentRuntime]:
    """Production runtime: real model + MCP clients + AsyncPostgresSaver, the
    outbox relay loop, and the startup resume-scan. Used by ``api.main``; the
    integration tests build :class:`IncidentRuntime` directly with fakes."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection
    from psycopg.rows import DictRow, dict_row
    from psycopg_pool import AsyncConnectionPool

    from sentinel.api.startup import resume_scan
    from sentinel.audit.collector import AuditCollectorClient
    from sentinel.audit.dispatch import prepare_audit_startup, run_checkpoint_dispatcher
    from sentinel.db.engine import create_engine, create_session_factory
    from sentinel.events.relay import run_relay
    from sentinel.events.retention import S3Archiver
    from sentinel.evidence.providers import HTTPRuntimeEvidenceProvider
    from sentinel.graph.builder import build_incident_graph
    from sentinel.graph.deps import ReadOnlyNodeDeps
    from sentinel.ha.activation import pause_for_acquisition
    from sentinel.ha.checkpoint import FencedPostgresSaver
    from sentinel.ha.fencing import create_fenced_session_factory
    from sentinel.ha.leadership import PostgresLeadership
    from sentinel.ha.supervisor import supervise_session
    from sentinel.llm import build_chat_model
    from sentinel.llm_budget import configured_model_prices, configured_prices, run_budget_monitor
    from sentinel.llm_rate_limit import LLMRateLimiter
    from sentinel.mcp.kubernetes import KubernetesMCPClient

    engine = create_engine(settings.database_url)
    try:
        async with engine.connect() as connection:
            identity = (
                await connection.execute(
                    text("SELECT tenant_id, tenant_name FROM deployment_identity")
                )
            ).one_or_none()
            if identity is None or tuple(identity) != (settings.tenant_id, settings.tenant_name):
                raise RuntimeError("configured tenant identity does not match the database")
    except BaseException:
        await engine.dispose()
        raise
    session_factory = create_session_factory(engine)
    registry = build_registry(settings)
    # AsyncPostgresSaver wants a raw psycopg conn string, not the SQLAlchemy URL.
    raw_url = settings.database_url.replace("+psycopg", "")

    stop = asyncio.Event()
    # A connection POOL backs the checkpointer (not a single connection), so a
    # dropped or blipped DB connection is replaced from the pool rather than
    # failing every in-flight graph run — real resilience, and it rides out a
    # local port-forward's brief reconnects (ADR 0012). The kwargs mirror what
    # AsyncPostgresSaver.from_conn_string sets on its single connection.
    async with AsyncConnectionPool[AsyncConnection[DictRow]](
        conninfo=raw_url,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        saver = AsyncPostgresSaver(pool)
        deps = ReadOnlyNodeDeps(
            session_factory=session_factory,
            registry=registry,
            tenant_id=settings.tenant_id,
            # The provider (anthropic | openai) is chosen by settings.llm_provider;
            # build_chat_model constructs it and passes the key from settings
            # explicitly (pydantic loads .env into Settings, not os.environ).
            chat_model=build_chat_model(settings),
            node_models={
                node: build_chat_model(settings, model_name=model)
                for node, model in settings.llm_node_models.items()
            },
            k8s_readonly=KubernetesMCPClient(
                settings.k8s_mcp_readonly_url, name="k8s-mcp-readonly"
            ),
            archiver=S3Archiver(settings.s3_bucket, region_name=settings.aws_region),
            runtime_evidence=(
                HTTPRuntimeEvidenceProvider(settings.runtime_evidence_url)
                if settings.runtime_evidence_url is not None
                else None
            ),
        )
        graph = build_incident_graph(deps, saver)
        runtime = IncidentRuntime(
            graph=graph,
            session_factory=session_factory,
            registry=registry,
            tenant_id=settings.tenant_id,
            identity_labels=settings.alert_identity_labels,
        )
        runtime.tracer = build_metadata_tracer(settings, runtime.metrics)
        runtime.set_serving(False)

        async def supervise() -> None:
            while not stop.is_set():
                try:
                    async with PostgresLeadership(
                        settings.database_url, settings.tenant_id
                    ) as leadership:
                        valid = False

                        def deactivate() -> None:
                            nonlocal valid
                            valid = False
                            runtime.set_serving(False)
                            runtime.metrics.llm_budget_enabled.set(0)

                        async def activate() -> None:
                            nonlocal valid
                            valid = True
                            workers: list[asyncio.Task[None]] = []
                            leader_stop = asyncio.Event()
                            audit_collector: AuditCollectorClient | None = None
                            try:
                                token = await leadership.advance_epoch()
                                fenced_factory = create_fenced_session_factory(engine, token)
                                await pause_for_acquisition(fenced_factory, token, registry)
                                if settings.audit_enabled:
                                    if (
                                        settings.audit_collector_url is None
                                        or settings.audit_collector_token is None
                                        or settings.audit_stream_id is None
                                    ):
                                        raise RuntimeError("audit configuration is incomplete")
                                    audit_collector = AuditCollectorClient(
                                        settings.audit_collector_url,
                                        settings.audit_collector_token,
                                    )
                                    await audit_collector.__aenter__()
                                    await prepare_audit_startup(
                                        fenced_factory,
                                        token,
                                        settings.audit_stream_id,
                                        audit_collector,
                                    )
                                    runtime.metrics.audit_enabled.set(1)
                                    runtime.metrics.audit_backlog_records.set(0)
                                if settings.llm_rate_limit_enabled:
                                    requests = settings.llm_requests_per_minute
                                    concurrent = settings.llm_max_concurrent
                                    wait = settings.llm_rate_wait_seconds
                                    if requests is None or concurrent is None or wait is None:
                                        raise RuntimeError("LLM rate limit settings are incomplete")
                                    deps.llm_rate_limiter = LLMRateLimiter(
                                        factory=fenced_factory,
                                        token=token,
                                        max_per_minute=requests,
                                        max_concurrent=concurrent,
                                        wait_seconds=wait,
                                        metrics=runtime.metrics,
                                    )
                                if settings.llm_budget_enabled:
                                    try:
                                        async with asyncio.timeout(5):
                                            async with tenant_scoped(
                                                fenced_factory, settings.tenant_id
                                            ) as (_, repo):
                                                await repo.recover_llm_usage(
                                                    current_epoch=token.epoch
                                                )
                                    except Exception as exc:  # noqa: BLE001 — warn-only accounting
                                        runtime.metrics.llm_accounting_failures.inc()
                                        accounting_log.error(
                                            "llm.usage_recovery_failed",
                                            failure_type=type(exc).__name__,
                                        )
                                    runtime.llm_recorder = LLMUsageRecorder(
                                        session_factory=fenced_factory,
                                        tenant_id=settings.tenant_id,
                                        epoch=token.epoch,
                                        provider=settings.llm_provider,
                                        model=(
                                            settings.openai_model
                                            if settings.llm_provider == "openai"
                                            else settings.anthropic_model
                                        ),
                                        prices=configured_prices(settings),
                                        prices_by_model=configured_model_prices(settings),
                                        metrics=runtime.metrics,
                                    )
                                    runtime.metrics.llm_budget_updated.set(0)
                                    runtime.metrics.llm_budget_enabled.set(1)
                                await leadership.setup_checkpoint_schema()
                                fenced_saver = FencedPostgresSaver(pool, token)
                                deps.session_factory = fenced_factory
                                runtime.configure_leader(
                                    build_incident_graph(deps, fenced_saver), fenced_factory
                                )
                                await resume_scan(fenced_factory, settings.tenant_id, registry)
                                if not valid:
                                    return
                                await runtime.recover_queued_starts()
                                if not valid:
                                    return
                                workers = [
                                    asyncio.create_task(
                                        run_relay(
                                            fenced_factory,
                                            registry,
                                            settings.tenant_id,
                                            stop=leader_stop,
                                            metrics=runtime.metrics,
                                        )
                                    ),
                                    asyncio.create_task(runtime.run_start_dispatcher(leader_stop)),
                                ]
                                if audit_collector is not None:
                                    workers.append(
                                        asyncio.create_task(
                                            run_checkpoint_dispatcher(
                                                fenced_factory,
                                                token,
                                                audit_collector,
                                                leader_stop,
                                                metrics=runtime.metrics,
                                            )
                                        )
                                    )
                                if settings.llm_budget_enabled:
                                    workers.append(
                                        asyncio.create_task(
                                            run_budget_monitor(
                                                fenced_factory,
                                                token,
                                                settings,
                                                runtime.metrics,
                                                leader_stop,
                                            )
                                        )
                                    )
                                runtime.set_serving(True)
                                done, _ = await asyncio.wait(
                                    workers, return_when=asyncio.FIRST_COMPLETED
                                )
                                for worker in done:
                                    worker.result()
                                raise RuntimeError("leader worker stopped unexpectedly")
                            finally:
                                deactivate()
                                runtime.metrics.audit_enabled.set(0)
                                leader_stop.set()
                                for worker in workers:
                                    worker.cancel()
                                await asyncio.gather(*workers, return_exceptions=True)
                                if audit_collector is not None:
                                    await audit_collector.aclose()
                                await runtime.drain_requests()
                                await runtime.aclose()

                        await supervise_session(
                            leadership,
                            stop,
                            activate,
                            deactivate,
                            on_loss=runtime.metrics.leadership_losses.inc,
                        )
                except Exception:  # noqa: BLE001 — no work runs without a monitored session
                    runtime.set_serving(False)
                    runtime.metrics.leadership_session_failures.inc()
                    log.exception("leadership.session_failed")
                if not stop.is_set():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), timeout=2)

        supervisor = asyncio.create_task(supervise())
        try:
            yield runtime
        finally:
            runtime.set_serving(False)
            stop.set()
            try:
                await supervisor
            finally:
                try:
                    if runtime.tracer is not None:
                        await runtime.tracer.aclose()
                finally:
                    await engine.dispose()
