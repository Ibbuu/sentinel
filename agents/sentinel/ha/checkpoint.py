"""Experimental fenced checkpoint saver; not integrated into the runtime."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from sentinel.ha.fencing import StaleLeadership
from sentinel.ha.token import LeadershipToken


class FencedPostgresSaver(AsyncPostgresSaver):
    """Keep the epoch lock on the same connection and transaction as checkpoint I/O.

    This overrides a private hook of the pinned LangGraph Postgres saver.
    Checkpoint schema migrations must run separately before any HA runtime.
    """

    def __init__(
        self, pool: AsyncConnectionPool[AsyncConnection[DictRow]], token: LeadershipToken
    ) -> None:
        super().__init__(pool)
        self._fence_pool = pool
        self._token = token

    async def setup(self) -> None:
        raise RuntimeError("checkpoint schema setup must be run separately")

    @asynccontextmanager
    async def _cursor(self, *, pipeline: bool = False) -> AsyncIterator[AsyncCursor[DictRow]]:
        async with (
            self.lock,
            self._fence_pool.connection() as conn,
            conn.transaction(),
            conn.cursor(binary=True, row_factory=dict_row) as cursor,
        ):
            await cursor.execute(
                "SELECT set_config('app.tenant_id', %s, true)", (str(self._token.tenant_id),)
            )
            result = await cursor.execute(
                "SELECT epoch FROM leadership_epochs WHERE tenant_id = %s FOR SHARE",
                (self._token.tenant_id,),
            )
            row = await result.fetchone()
            if row is None or row["epoch"] != self._token.epoch:
                raise StaleLeadership("leadership epoch is no longer current")
            yield cursor
