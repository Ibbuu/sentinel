"""Bounded process-local metrics; no incident or tenant identifiers."""

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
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
        self.graph_runs_started = Counter(
            "sentinel_graph_runs_started",
            "Background graph runs that began execution in this process.",
            registry=self.registry,
        )
        self.graph_runs_active = Gauge(
            "sentinel_graph_runs_active",
            "Background graph runs currently executing or handling failure.",
            registry=self.registry,
        )
        self.graph_run_duration = Histogram(
            "sentinel_graph_run_duration_seconds",
            "Background graph run duration, including failure handling.",
            ["outcome"],
            buckets=(0.1, 0.5, 1, 5, 15, 30, 60, 120, 300, 600, 1800),
            registry=self.registry,
        )
        for outcome in ("completed", "failed", "cancelled"):
            self.graph_run_duration.labels(outcome=outcome)
        self.trace_export_failures = Counter(
            "sentinel_trace_export_failures",
            "Metadata trace export attempts that failed.",
            registry=self.registry,
        )
        self.trace_records_dropped = Counter(
            "sentinel_trace_records_dropped",
            "Sampled metadata trace records discarded before export.",
            registry=self.registry,
        )
        self.llm_accounting_failures = Counter(
            "sentinel_llm_accounting_failures",
            "Best-effort model accounting operations that failed or timed out.",
            registry=self.registry,
        )
        self.llm_rate_state_failures = Counter(
            "sentinel_llm_rate_state_failures",
            "Shared LLM rate-limit state operations that failed or expired.",
            registry=self.registry,
        )
        self.llm_rate_timeouts = Counter(
            "sentinel_llm_rate_timeouts",
            "Model calls rejected after waiting for a shared permit.",
            registry=self.registry,
        )
        self.llm_budget_enabled = Gauge(
            "sentinel_llm_budget_enabled",
            "Whether monthly budget monitoring is enabled on this leader.",
            registry=self.registry,
        )
        self.llm_budget_tokens = Gauge(
            "sentinel_llm_monthly_tokens", "Observed monthly model tokens.", registry=self.registry
        )
        self.llm_budget_usd = Gauge(
            "sentinel_llm_monthly_estimated_usd",
            "Estimated observed monthly model cost in USD.",
            registry=self.registry,
        )
        self.llm_budget_warning = Gauge(
            "sentinel_llm_budget_warning",
            "Whether the configured budget warning threshold has been reached.",
            ["kind"],
            registry=self.registry,
        )
        for kind in ("tokens", "spend"):
            self.llm_budget_warning.labels(kind=kind)
        self.llm_budget_uncertain = Gauge(
            "sentinel_llm_usage_uncertain_calls",
            "Current month's pending, unknown, or unpriced calls.",
            registry=self.registry,
        )
        self.llm_budget_updated = Gauge(
            "sentinel_llm_budget_snapshot_timestamp_seconds",
            "Time of the last successful monthly budget snapshot.",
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
        self.audit_enabled = Gauge(
            "sentinel_audit_enabled",
            "Whether independent audit checkpointing is active on this leader.",
            registry=self.registry,
        )
        self.audit_checkpoint_deliveries = Counter(
            "sentinel_audit_checkpoint_deliveries",
            "Audit checkpoint delivery outcomes.",
            ["outcome"],
            registry=self.registry,
        )
        for outcome in ("delivered", "failed", "blocked"):
            self.audit_checkpoint_deliveries.labels(outcome=outcome)
        self.audit_backlog_records = Gauge(
            "sentinel_audit_uncheckpointed_records",
            "Unacknowledged audit records on this leader.",
            registry=self.registry,
        )

    def render(self, *, serving: bool) -> bytes:
        self.leader.set(1 if serving else 0)
        return generate_latest(self.registry)


METRICS_CONTENT_TYPE = CONTENT_TYPE_LATEST
