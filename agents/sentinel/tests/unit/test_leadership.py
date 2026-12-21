"""Leader probe timeout must not wait for a stuck query's cancellation."""

import asyncio
from uuid import uuid4

import pytest

from sentinel.ha.leadership import PostgresLeadership


async def test_probe_timeout_signals_loss_before_cancellation_finishes() -> None:
    release = asyncio.Event()
    cancelled = asyncio.Event()

    class StuckConnection:
        async def execute(self, query: str) -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

    leader = PostgresLeadership("postgresql://unused", uuid4(), probe_timeout=0.01)
    leader._connection = StuckConnection()
    leader._acquired = True
    try:
        assert await asyncio.wait_for(leader.wait_for_loss(asyncio.Event()), timeout=1)
        await asyncio.wait_for(cancelled.wait(), timeout=1)
    finally:
        release.set()
        await asyncio.sleep(0)


def test_invalid_probe_timeout_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        PostgresLeadership("postgresql://unused", uuid4(), probe_timeout=0)
