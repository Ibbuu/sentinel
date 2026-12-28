"""Bounded process-local metrics; no incident or tenant identifiers."""

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
)


class RuntimeMetrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.leader = Gauge(
            "sentinel_leader",
            "Whether this process is admitting active-leader requests.",
            registry=self.registry,
        )
        self.graph_run_failures = Counter(
            "sentinel_graph_run_failures",
            "Background graph runs that raised an exception.",
            registry=self.registry,
        )
        self.event_deliveries = Counter(
            "sentinel_event_deliveries",
            "Delivery outcomes committed by this process.",
            ["outcome"],
            registry=self.registry,
        )
        for outcome in ("delivered", "retried", "dead_lettered"):
            self.event_deliveries.labels(outcome=outcome)
        self.relay_pass_failures = Counter(
            "sentinel_event_relay_pass_failures",
            "Outbox relay transactions that failed.",
            registry=self.registry,
        )
        self.leadership_session_failures = Counter(
            "sentinel_leadership_session_failures",
            "Leadership session or activation failures.",
            registry=self.registry,
        )
        self.leadership_losses = Counter(
            "sentinel_leadership_losses",
            "Detected leadership losses.",
            registry=self.registry,
        )

    def render(self, *, serving: bool) -> bytes:
        self.leader.set(1 if serving else 0)
        return generate_latest(self.registry)


METRICS_CONTENT_TYPE = CONTENT_TYPE_LATEST
