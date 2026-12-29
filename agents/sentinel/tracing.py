"""Opt-in, bounded metadata-only LangSmith run export."""

import asyncio
import logging
import random
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4

from langsmith import Client
from langsmith.utils import LangSmithRetry

from sentinel.config import Settings
from sentinel.metrics import RuntimeMetrics

log = logging.getLogger(__name__)
RunOutcome = Literal["completed", "failed", "cancelled"]


@dataclass(frozen=True)
class RunRecord:
    start: datetime
    end: datetime
    outcome: RunOutcome


class MetadataTracer:
    def __init__(
        self, client: Client, project: str, sampling_rate: float, metrics: RuntimeMetrics
    ) -> None:
        self._client = client
        self._project = project
        self._sampling_rate = sampling_rate
        self._metrics = metrics
        self._queue: asyncio.Queue[RunRecord] = asyncio.Queue(maxsize=256)
        self._worker = asyncio.create_task(self._run())

    def record(self, record: RunRecord) -> None:
        if random.random() >= self._sampling_rate:
            return
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self._metrics.trace_records_dropped.inc()
            log.warning("tracing.queue_full")

    async def _run(self) -> None:
        while True:
            record = await self._queue.get()
            try:
                await asyncio.to_thread(
                    self._client.create_run,
                    id=uuid4(),
                    name="sentinel.graph_run",
                    run_type="chain",
                    inputs={},
                    outputs={"outcome": record.outcome},
                    start_time=record.start,
                    end_time=record.end,
                    project_name=self._project,
                )
            except Exception:  # noqa: BLE001 — telemetry must not stop incident handling
                self._metrics.trace_export_failures.inc()
                log.warning("tracing.export_failed")
            finally:
                self._queue.task_done()

    async def aclose(self) -> None:
        try:
            await asyncio.wait_for(self._queue.join(), timeout=5)
        except TimeoutError:
            while not self._queue.empty():
                self._queue.get_nowait()
                self._queue.task_done()
                self._metrics.trace_records_dropped.inc()
            log.warning("tracing.shutdown_incomplete")
        finally:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)


def build_metadata_tracer(settings: Settings, metrics: RuntimeMetrics) -> MetadataTracer | None:
    if settings.tracing_endpoint is None:
        return None
    if (
        settings.tracing_api_key is None
        or settings.tracing_project is None
        or settings.tracing_sampling_rate is None
    ):
        raise ValueError("all tracing settings must be configured together")
    client = Client(
        api_urls={settings.tracing_endpoint: settings.tracing_api_key.get_secret_value()},
        auto_batch_tracing=False,
        retry_config=LangSmithRetry(total=0),
        timeout_ms=(1000, 2000),
        tracing_mode="langsmith",
        tracing_sampling_rate=1.0,
        omit_traced_runtime_info=True,
    )
    client.session.trust_env = False
    client.session.max_redirects = 0
    return MetadataTracer(client, settings.tracing_project, settings.tracing_sampling_rate, metrics)
