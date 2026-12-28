"""Fixtures for the integration tier: a real Postgres via testcontainers.

Requires Docker (present on the GitHub-hosted CI runners; these tests are
marked ``integration`` and excluded from the default offline run). The
testcontainers import is lazy — inside the fixture — so that collecting
these modules in a unit-only run (where testcontainers isn't installed)
does not fail.
"""

import os
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, tool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import sentinel.db as sentinel_db
from sentinel.db.engine import create_session_factory
from sentinel.db.repository import tenant_scoped
from sentinel.tenancy import DEFAULT_TENANT_ID

MIGRATIONS_DIR = Path(sentinel_db.__file__).parent / "migrations"


class FakeToolCallingModel(BaseChatModel):
    """A chat model create_react_agent accepts: ``bind_tools`` returns self,
    and it emits a preset sequence of messages (JSON plans for the planner,
    tool-call messages for the kubernetes agent)."""

    responses: list[BaseMessage]
    i: int = 0

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:  # type: ignore[no-untyped-def]
        message = self.responses[self.i]
        self.i += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    def bind_tools(self, tools, **kwargs):  # type: ignore[no-untyped-def]
        return self

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling"


class FakeK8sClient:
    """Stand-in for KubernetesMCPClient — returns preset tools, no MCP."""

    def __init__(self, tools: Sequence[BaseTool]) -> None:
        self._tools = list(tools)

    async def get_tools(self) -> list[BaseTool]:
        return self._tools


class FakeArchiver:
    """Records archive calls instead of writing to S3."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, bytes]] = []

    async def archive(self, *, key: str, body: bytes) -> None:
        self.writes.append((key, body))


def alembic_config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    # Point the integration tier at an existing Postgres via SENTINEL_TEST_PG_URL
    # (a `postgresql+psycopg://…` URL) when Docker is unavailable — e.g. a
    # throwaway RDS through a port-forward. Otherwise spin up a disposable
    # container (the CI default).
    external = os.environ.get("SENTINEL_TEST_PG_URL")
    if external:
        yield external
        return
    from testcontainers.postgres import PostgresContainer

    # driver="psycopg" -> postgresql+psycopg:// (the v3 driver this project
    # standardises on, usable by both the sync Alembic run and the async ORM).
    with PostgresContainer("postgres:16", driver="psycopg") as postgres:
        yield postgres.get_connection_url()


@pytest.fixture
def migration_config(postgres_url: str) -> Config:
    """An Alembic config pointed at the test database. Shared via a fixture
    (not a cross-module import from conftest, which pytest can't resolve)."""

    return alembic_config(postgres_url)


@pytest.fixture
async def migrated_async_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """Apply the migration, hand back an async engine, tear back down to base
    so each test starts from a clean schema."""

    cfg = alembic_config(postgres_url)
    command.upgrade(cfg, "head")
    engine = create_async_engine(postgres_url)
    try:
        yield engine
    finally:
        await engine.dispose()
        command.downgrade(cfg, "base")


@pytest.fixture
async def db_session(migrated_async_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """An AsyncSession built the way production does — via the shared session
    factory (expire_on_commit=False), so committed ORM objects stay readable
    without a sync lazy-reload (which would raise MissingGreenlet)."""

    factory = create_session_factory(migrated_async_engine)
    async with factory() as session:
        # Bind app.tenant_id at SESSION level (is_local=false) so it survives the
        # frequent commits these tests do — RLS (migration 0006) is fail-closed,
        # so raw db_session reads/writes of tenant-scoped tables would otherwise
        # error. Production paths use tenant_scoped()'s SET LOCAL instead; the
        # dedicated RLS tier sets the tenant explicitly per connection.
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, false)"),
            {"tid": str(DEFAULT_TENANT_ID)},
        )
        await session.commit()
        yield session


@pytest.fixture
def session_factory(
    migrated_async_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    """The production-style session factory the nodes open their own
    transactions from (separate from ``db_session``, which tests read with)."""
    return create_session_factory(migrated_async_engine)


@pytest.fixture
async def incident(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[UUID, UUID]:
    """Create an incident (child rows FK to it) and return
    ``(incident_id, correlation_id)``."""
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_session, repo):
        row = await repo.add_incident(
            correlation_id=uuid4(),
            status="investigating",
            alert_source="alertmanager",
            alert_payload={"alertname": "PodDown"},
        )
        return (row.id, row.correlation_id)


@pytest.fixture
def make_chat_model() -> Callable[[Sequence[BaseMessage]], FakeToolCallingModel]:
    def _make(responses: Sequence[BaseMessage]) -> FakeToolCallingModel:
        return FakeToolCallingModel(responses=list(responses))

    return _make


@pytest.fixture
def sample_tool() -> BaseTool:
    @tool
    def get_pod_status(pod_name: str) -> str:
        """Get the status of a pod."""
        return f"pod {pod_name}: CrashLoopBackOff (OOMKilled)"

    return get_pod_status


@pytest.fixture
def make_k8s_client() -> Callable[[Sequence[BaseTool]], FakeK8sClient]:
    def _make(tools: Sequence[BaseTool]) -> FakeK8sClient:
        return FakeK8sClient(tools)

    return _make


@pytest.fixture
def fake_archiver() -> FakeArchiver:
    return FakeArchiver()


@pytest.fixture
def legacy_pending_approval_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate an approval persisted by a pre-policy graph before its interrupt."""
    from sentinel.graph.nodes.risk import risk

    async def legacy_risk(state, deps):  # type: ignore[no-untyped-def]
        async with tenant_scoped(deps.session_factory, deps.tenant_id) as (_session, repo):
            approval = await repo.pending_approval(state["incident_id"])
            if approval is None:
                await repo.add_approval(
                    incident_id=state["incident_id"],
                    proposed_action={
                        "action_type": "pods_delete",
                        "action_input": {"name": "cart", "namespace": "default"},
                        "recommendation": "Review the workload.",
                    },
                    reason="legacy approval",
                    expected_impact="pod recreated",
                    risk_score=0.5,
                    rollback_plan="review",
                    verification={},
                )
        return await risk(state, deps)

    monkeypatch.setattr("sentinel.graph.builder.risk", legacy_risk)


@pytest.fixture(autouse=True)
def _fast_verification_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    """The verification node polls with real sleeps to confirm recovery is
    *stable* (ADR 0012); zero the interval so the integration graph runs fast.
    The polling logic (consecutive passes) is unchanged."""
    monkeypatch.setattr("sentinel.graph.nodes.verification._VERIFY_INTERVAL_SECONDS", 0)
