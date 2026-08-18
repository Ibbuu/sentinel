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
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.config import Settings
from sentinel.db.repository import TenantScopedRepository
from sentinel.egress.slack import EVENT_TYPES, SUBSCRIBER_NAME, SlackEgressAdapter
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.state import IncidentState
from sentinel.ingesters.alertmanager import AlertmanagerIngester
from sentinel.ingesters.manual import ManualIngester
from sentinel.ingesters.service import IngestResult, IngestService

log = logging.getLogger(__name__)

#: Statuses from which an incident never moves again — a failed background run
#: must not overwrite one of these.
_TERMINAL_STATUSES = frozenset({"closed", "failed", "failed_awaiting_human", "rejected"})


class ApprovalNotFound(Exception):
    """No approval with that id for this tenant."""


class ApprovalAlreadyDecided(Exception):
    """The approval already has a decision — resuming again would double-run."""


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

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    def _thread_config(self, incident_id: UUID) -> RunnableConfig:
        # A generous recursion limit: the remediation loop (up to 3 attempts, each
        # re-investigating) visits many nodes, well past LangGraph's default 25.
        return {
            "configurable": {"thread_id": f"{self._tenant_id}:{incident_id}"},
            "recursion_limit": 60,
        }

    def _spawn(self, incident_id: UUID, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(self._guard(incident_id, coro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _guard(self, incident_id: UUID, coro: Any) -> None:
        try:
            await coro
        except Exception:  # noqa: BLE001 — a background run must not crash the loop
            log.exception("graph.run_failed")
            # A node raised (MCP outage, exhausted LLM retries, a bug). Without
            # this the incident would sit at 'open' forever, invisible to the
            # operator. Drive it to a terminal 'failed' state instead — unless it
            # is legitimately paused awaiting a human (a pending approval), which
            # the resume flow still owns.
            await self._mark_failed(incident_id)

    async def _mark_failed(self, incident_id: UUID) -> None:
        try:
            async with self._session_factory() as session, session.begin():
                repo = TenantScopedRepository(session, self._tenant_id)
                incident = await repo.get_incident(incident_id)
                if incident is None or incident.status in _TERMINAL_STATUSES:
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
        self._spawn(incident_id, self._graph.ainvoke(state, self._thread_config(incident_id)))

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
        self, approval_id: UUID, *, decision: str, decided_by: str, notes: str | None
    ) -> UUID:
        """Validate the approval is pending, then resume its thread in the
        background. Returns the incident id. The risk node writes the decision
        on the resume pass (ADR 0006 amendment)."""
        async with self._session_factory() as session:
            repo = TenantScopedRepository(session, self._tenant_id)
            approval = await repo.get_approval(approval_id)
            if approval is None:
                raise ApprovalNotFound(str(approval_id))
            if approval.decision is not None:
                raise ApprovalAlreadyDecided(str(approval_id))
            incident_id = approval.incident_id

        self._spawn(
            incident_id,
            self._graph.ainvoke(
                Command(resume={"decision": decision, "decided_by": decided_by, "notes": notes}),
                self._thread_config(incident_id),
            ),
        )
        return incident_id

    async def wait_idle(self) -> None:
        """Await all in-flight background runs. For tests that need the graph
        to reach its next pause/completion deterministically rather than
        sleeping."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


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
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    from sentinel.api.startup import resume_scan
    from sentinel.db.engine import create_engine, create_session_factory
    from sentinel.events.relay import run_relay
    from sentinel.events.retention import S3Archiver
    from sentinel.graph.builder import build_incident_graph
    from sentinel.graph.deps import WriteNodeDeps
    from sentinel.llm import build_chat_model
    from sentinel.mcp.kubernetes import KubernetesMCPClient

    engine = create_engine(settings.database_url)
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
    async with AsyncConnectionPool(
        conninfo=raw_url,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        # row_factory=dict_row is set via kwargs above (what the saver needs),
        # but mypy can't infer it through the kwargs dict, so the pool's static
        # type is the default tuple-row — the ignore is that gap, not a real one.
        saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        await saver.setup()
        deps = WriteNodeDeps(
            session_factory=session_factory,
            registry=registry,
            tenant_id=settings.default_tenant_id,
            # The provider (anthropic | openai) is chosen by settings.llm_provider;
            # build_chat_model constructs it and passes the key from settings
            # explicitly (pydantic loads .env into Settings, not os.environ).
            chat_model=build_chat_model(settings),
            k8s_readonly=KubernetesMCPClient(
                settings.k8s_mcp_readonly_url, name="k8s-mcp-readonly"
            ),
            k8s_write=KubernetesMCPClient(settings.k8s_mcp_write_url, name="k8s-mcp-write"),
            archiver=S3Archiver(settings.s3_bucket, region_name=settings.aws_region),
        )
        graph = build_incident_graph(deps, saver)
        runtime = IncidentRuntime(
            graph=graph,
            session_factory=session_factory,
            registry=registry,
            tenant_id=settings.default_tenant_id,
            identity_labels=settings.alert_identity_labels,
        )
        relay_task = asyncio.create_task(run_relay(session_factory, registry, stop=stop))
        await resume_scan(session_factory, settings.default_tenant_id, registry)
        try:
            yield runtime
        finally:
            stop.set()
            await runtime.aclose()
            with contextlib.suppress(Exception):
                await relay_task
            await engine.dispose()
