"""Experimental supervision primitive; not wired into the runtime.

This does not fence transactions on other connections or external requests.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

log = logging.getLogger(__name__)


class LeadershipSession(Protocol):
    async def try_acquire(self) -> bool: ...

    async def wait_for_loss(self, stop: asyncio.Event) -> bool: ...


async def supervise_session(
    leadership: LeadershipSession,
    stop: asyncio.Event,
    activate: Callable[[], Awaitable[None]],
    deactivate: Callable[[], None],
    *,
    retry_interval: float = 2,
    on_loss: Callable[[], None] | None = None,
) -> None:
    """Wait for leadership and stop the executor immediately on loss.

    The caller owns the leadership session and must keep it open until this
    function returns, including while cancellation of the executor drains.
    """
    while not stop.is_set():
        if not await leadership.try_acquire():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=retry_interval)
            continue
        if stop.is_set():
            return

        worker = asyncio.ensure_future(activate())
        monitor = asyncio.create_task(leadership.wait_for_loss(stop))
        lost_detected = False
        try:
            done, _ = await asyncio.wait({worker, monitor}, return_when=asyncio.FIRST_COMPLETED)
            if monitor in done:
                # Surface monitor exceptions: an unexpected monitor failure is loss.
                lost = monitor.result()
                if lost:
                    log.error("leadership.lost")
                    lost_detected = True
                elif not stop.is_set():
                    raise RuntimeError("leadership monitor stopped unexpectedly")
            elif worker in done:
                worker.result()
                if not stop.is_set():
                    raise RuntimeError("leadership executor stopped unexpectedly")
        finally:
            deactivate()
            worker.cancel()
            monitor.cancel()
            if lost_detected and on_loss is not None:
                on_loss()
            await asyncio.gather(worker, monitor, return_exceptions=True)
        # A session lock cannot be reacquired safely on this session after
        # loss or shutdown; its owner must close the connection.
        return
