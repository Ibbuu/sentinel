"""Leadership loss closes admission before cancelling executor work."""

import asyncio

import pytest

from sentinel.ha.supervisor import supervise_session


async def test_loss_closes_admission_before_draining_worker() -> None:
    entered, lost, draining, finish = (asyncio.Event() for _ in range(4))
    admitted = True
    losses = 0

    class Leadership:
        async def try_acquire(self) -> bool:
            return True

        async def wait_for_loss(self, stop: asyncio.Event) -> bool:
            await lost.wait()
            return True

    async def worker() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert not admitted
            draining.set()
            await finish.wait()

    def deactivate() -> None:
        nonlocal admitted
        admitted = False

    def on_loss() -> None:
        nonlocal losses
        assert not admitted
        losses += 1

    task = asyncio.create_task(
        supervise_session(Leadership(), asyncio.Event(), worker, deactivate, on_loss=on_loss)
    )
    await asyncio.wait_for(entered.wait(), 1)
    lost.set()
    await asyncio.wait_for(draining.wait(), 1)
    assert not task.done()
    finish.set()
    await asyncio.wait_for(task, 1)
    assert losses == 1


async def test_monitor_failure_still_deactivates_and_drains() -> None:
    deactivated = False

    class Leadership:
        async def try_acquire(self) -> bool:
            return True

        async def wait_for_loss(self, stop: asyncio.Event) -> bool:
            raise RuntimeError("probe failed")

    async def worker() -> None:
        await asyncio.Event().wait()

    def deactivate() -> None:
        nonlocal deactivated
        deactivated = True

    with pytest.raises(RuntimeError, match="probe failed"):
        await supervise_session(Leadership(), asyncio.Event(), worker, deactivate)
    assert deactivated


async def test_standby_does_not_activate() -> None:
    tried = asyncio.Event()
    stop = asyncio.Event()
    activated = False

    class Leadership:
        async def try_acquire(self) -> bool:
            tried.set()
            return False

        async def wait_for_loss(self, stop: asyncio.Event) -> bool:
            raise AssertionError("standby must not monitor ownership")

    async def worker() -> None:
        nonlocal activated
        activated = True

    task = asyncio.create_task(supervise_session(Leadership(), stop, worker, lambda: None))
    await asyncio.wait_for(tried.wait(), 1)
    stop.set()
    await asyncio.wait_for(task, 1)
    assert not activated


async def test_unexpected_monitor_exit_is_reported() -> None:
    class Leadership:
        async def try_acquire(self) -> bool:
            return True

        async def wait_for_loss(self, stop: asyncio.Event) -> bool:
            return False

    async def worker() -> None:
        await asyncio.Event().wait()

    with pytest.raises(RuntimeError, match="monitor stopped unexpectedly"):
        await supervise_session(Leadership(), asyncio.Event(), worker, lambda: None)
