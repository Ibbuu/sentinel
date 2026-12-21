"""Helpers for waiting for Postgres to release a terminated leader session."""

import asyncio

from sentinel.ha.leadership import PostgresLeadership


async def acquire_after_loss(leadership: PostgresLeadership) -> None:
    async def acquire() -> None:
        while not await leadership.try_acquire():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(acquire(), timeout=10)
