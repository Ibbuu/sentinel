"""Egress adapters — the outbound side of the integration strategy (ADR 0005).

Phase 1 ships only the base Protocol here; the concrete Slack adapter lands
in chunk 5. Adapters (and in-process subscribers) are dispatched to by the
outbox relay for the event types they registered interest in.
"""
