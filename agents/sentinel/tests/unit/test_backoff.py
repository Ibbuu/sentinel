"""Unit tests for the relay's backoff math."""

import random
from datetime import UTC, datetime

from sentinel.events.relay import (
    BASE_BACKOFF_SECONDS,
    JITTER_FRACTION,
    MAX_BACKOFF_SECONDS,
    compute_next_attempt,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_backoff_doubles_within_jitter_bounds() -> None:
    for attempts in range(1, 6):
        base = min(BASE_BACKOFF_SECONDS * 2**attempts, MAX_BACKOFF_SECONDS)
        # Try several rng seeds so we exercise the jitter range.
        for seed in range(20):
            nxt = compute_next_attempt(attempts, now=NOW, rng=random.Random(seed))
            delta = (nxt - NOW).total_seconds()
            assert base * (1 - JITTER_FRACTION) <= delta <= base * (1 + JITTER_FRACTION)


def test_backoff_is_capped_at_one_hour() -> None:
    # Large attempt counts saturate the cap (± jitter), never grow unbounded.
    for seed in range(20):
        delta = (compute_next_attempt(30, now=NOW, rng=random.Random(seed)) - NOW).total_seconds()
        assert delta >= MAX_BACKOFF_SECONDS * (1 - JITTER_FRACTION)
        assert delta <= MAX_BACKOFF_SECONDS * (1 + JITTER_FRACTION)


def test_next_attempt_is_in_the_future() -> None:
    assert compute_next_attempt(1, now=NOW, rng=random.Random(0)) > NOW
