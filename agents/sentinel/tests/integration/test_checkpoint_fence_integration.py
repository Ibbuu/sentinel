"""Verify checkpoint database operations are fenced on their own connection."""

from typing import TypedDict

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from sentinel.ha.checkpoint import FencedPostgresSaver
from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.leadership import PostgresLeadership
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.leadership_helpers import acquire_after_loss

pytestmark = pytest.mark.integration


class GraphState(TypedDict):
    value: int


async def test_langgraph_can_resume_with_successor_checkpoint_saver(
    postgres_url: str, migrated_async_engine
) -> None:
    raw_url = postgres_url.replace("+psycopg", "")
    async with AsyncPostgresSaver.from_conn_string(raw_url) as setup_saver:
        await setup_saver.setup()
    async with (
        PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as old,
        AsyncConnectionPool(
            conninfo=raw_url,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        ) as pool,
    ):
        assert await old.try_acquire()
        token = await old.advance_epoch()
        builder = StateGraph(GraphState)
        builder.add_node("increment", lambda state: {"value": state["value"] + 1})
        builder.add_edge(START, "increment")
        builder.add_edge("increment", END)
        config = {"configurable": {"thread_id": "fenced-graph"}}
        graph = builder.compile(checkpointer=FencedPostgresSaver(pool, token))
        assert (await graph.ainvoke({"value": 1}, config))["value"] == 2
        async with await psycopg.AsyncConnection.connect(raw_url, autocommit=True) as admin:
            await admin.execute("SELECT pg_terminate_backend(%s)", (old.backend_pid,))
        async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as successor:
            await acquire_after_loss(successor)
            next_token = await successor.advance_epoch()
            next_graph = builder.compile(checkpointer=FencedPostgresSaver(pool, next_token))
            assert (await next_graph.aget_state(config)).values["value"] == 2
            with pytest.raises(StaleLeadership):
                await graph.aget_state(config)
            assert (await next_graph.ainvoke({"value": 10}, config))["value"] == 11
            await next_graph.checkpointer.adelete_thread("fenced-graph")


async def test_stale_checkpoint_operations_cannot_change_successor_state(
    postgres_url: str, migrated_async_engine
) -> None:
    raw_url = postgres_url.replace("+psycopg", "")
    async with AsyncPostgresSaver.from_conn_string(raw_url) as setup_saver:
        await setup_saver.setup()
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as old:
        assert await old.try_acquire()
        token = await old.advance_epoch()
        async with AsyncConnectionPool(
            conninfo=raw_url,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        ) as pool:
            stale = FencedPostgresSaver(pool, token)
            config = {"configurable": {"thread_id": "fence-test", "checkpoint_ns": ""}}
            config = await stale.aput(config, empty_checkpoint(), {}, {})
            await stale.aput_writes(config, [("test", "old")], "task")
            assert await stale.aget_tuple(config) is not None
            async with await psycopg.AsyncConnection.connect(raw_url, autocommit=True) as admin:
                await admin.execute("SELECT pg_terminate_backend(%s)", (old.backend_pid,))
            async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as successor:
                await acquire_after_loss(successor)
                next_token = await successor.advance_epoch()
                current = FencedPostgresSaver(pool, next_token)
                assert await current.aget_tuple(config) is not None
                with pytest.raises(StaleLeadership):
                    await stale.aput(config, empty_checkpoint(), {}, {})
                with pytest.raises(StaleLeadership):
                    await stale.aput_writes(config, [("test", "stale")], "task2")
                with pytest.raises(StaleLeadership):
                    await stale.adelete_thread("fence-test")
                with pytest.raises(StaleLeadership):
                    await stale.aget_tuple(config)
                checkpoint = await current.aget_tuple(config)
                assert checkpoint is not None
                assert checkpoint.pending_writes == [("task", "test", "old")]
                await current.adelete_thread("fence-test")


async def test_fenced_saver_refuses_checkpoint_schema_setup(
    postgres_url: str, migrated_async_engine
) -> None:
    async with PostgresLeadership(postgres_url, DEFAULT_TENANT_ID) as leader:
        assert await leader.try_acquire()
        token = await leader.advance_epoch()
        async with AsyncConnectionPool(conninfo=postgres_url.replace("+psycopg", "")) as pool:
            with pytest.raises(RuntimeError, match="separately"):
                await FencedPostgresSaver(pool, token).setup()
