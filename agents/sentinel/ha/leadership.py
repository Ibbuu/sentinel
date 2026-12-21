"""Dedicated Postgres session advisory lock; not external-write fencing."""

import asyncio
import contextlib
import hashlib
import logging
from types import TracebackType
from typing import Any
from uuid import UUID

import psycopg

from sentinel.ha.token import LeadershipToken

log = logging.getLogger(__name__)


class PostgresLeadership:
    """Own a dedicated session lock until exit or loss of the connection.

    The URL must address Postgres directly or use session pooling. Transaction
    poolers cannot preserve a session-level advisory lock.
    """

    def __init__(
        self,
        database_url: str,
        tenant_id: UUID,
        *,
        probe_interval: float = 2,
        probe_timeout: float = 5,
    ) -> None:
        if probe_interval <= 0 or probe_timeout <= 0:
            raise ValueError("leadership probe interval and timeout must be positive")
        self._url = database_url.replace("+psycopg", "")
        self._tenant_id = tenant_id
        digest = hashlib.sha256(b"sentinel-leader:" + tenant_id.bytes).digest()
        self._key = int.from_bytes(digest[:8], byteorder="big", signed=True)
        self._interval = probe_interval
        self._timeout = probe_timeout
        self._connection: psycopg.AsyncConnection | None = None
        self._acquired = False
        self._acquisition_lock = asyncio.Lock()

    async def __aenter__(self) -> "PostgresLeadership":
        if self._connection is not None:
            raise RuntimeError("leadership session already open")
        self._connection = await psycopg.AsyncConnection.connect(self._url, autocommit=True)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._connection is not None:
            await self._connection.close()
        self._connection = None
        self._acquired = False

    @property
    def backend_pid(self) -> int:
        if self._connection is None:
            raise RuntimeError("leadership session is not open")
        return self._connection.info.backend_pid

    async def try_acquire(self) -> bool:
        async with self._acquisition_lock:
            if self._connection is None:
                raise RuntimeError("leadership session is not open")
            if self._acquired:
                raise RuntimeError("leadership already acquired")
            cursor = await self._connection.execute("SELECT pg_try_advisory_lock(%s)", (self._key,))
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("Postgres returned no advisory-lock result")
            self._acquired = bool(row[0])
            return self._acquired

    async def wait_for_loss(self, stop: asyncio.Event) -> bool:
        """Return True on connection failure; False only on requested shutdown."""
        if self._connection is None or not self._acquired:
            raise RuntimeError("leadership is not acquired")
        while not stop.is_set():
            probe = asyncio.ensure_future(self._connection.execute("SELECT 1"))
            try:
                done, _ = await asyncio.wait({probe}, timeout=self._timeout)
            except asyncio.CancelledError:
                probe.cancel()
                raise
            if not done:
                probe.cancel()
                probe.add_done_callback(self._consume_cancelled_probe)
                log.error("leadership.probe_timed_out")
                self._acquired = False
                return True
            try:
                probe.result()
            except (psycopg.Error, OSError):
                log.exception("leadership.connection_lost")
                self._acquired = False
                return True
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._interval)
        return False

    async def advance_epoch(self) -> LeadershipToken:
        """Advance the epoch on the same session that owns the advisory lock.

        This primitive does not pause writes or make the runtime HA-safe.
        """
        async with self._acquisition_lock:
            if self._connection is None or not self._acquired:
                raise RuntimeError("leadership is not acquired")
            async with self._connection.transaction():
                await self._connection.execute(
                    "SELECT set_config('app.tenant_id', %s, true)", (str(self._tenant_id),)
                )
                cursor = await self._connection.execute(
                    "INSERT INTO leadership_epochs (tenant_id, epoch) VALUES (%s, 1) "
                    "ON CONFLICT (tenant_id) DO UPDATE "
                    "SET epoch = leadership_epochs.epoch + 1 RETURNING epoch",
                    (self._tenant_id,),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise RuntimeError("Postgres returned no leadership epoch")
            return LeadershipToken(tenant_id=self._tenant_id, epoch=row[0])

    async def setup_checkpoint_schema(self) -> None:
        """Run autocommit-only checkpoint migrations on the lock-owning session."""
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        if self._connection is None or not self._acquired:
            raise RuntimeError("leadership is not acquired")
        # Saver cursors specify dict_row explicitly; psycopg's connection type
        # does not reflect that cursor-level row factory.
        saver = AsyncPostgresSaver(self._connection)  # type: ignore[arg-type]
        await saver.setup()

    @staticmethod
    def _consume_cancelled_probe(task: asyncio.Future[Any]) -> None:
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 — report cleanup failure after leadership was lost
            log.exception("leadership.probe_cleanup_failed")
