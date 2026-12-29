"""Provider-neutral token normalization and explicitly estimated pricing."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

_MAX_COUNT = 2**63 - 1
_MILLION = Decimal(1_000_000)
_COST_QUANTUM = Decimal("0.000000000001")


@dataclass(frozen=True)
class ModelPrices:
    input_per_million: Decimal
    output_per_million: Decimal
    cache_read_per_million: Decimal | None = None
    cache_creation_per_million: Decimal | None = None

    def __post_init__(self) -> None:
        for value in (
            self.input_per_million,
            self.output_per_million,
            self.cache_read_per_million,
            self.cache_creation_per_million,
        ):
            if value is not None and (not value.is_finite() or value < 0 or value > 10**9):
                raise ValueError("model prices must be finite nonnegative USD per million tokens")


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cache_read: int
    cache_creation: int
    unsupported_details: bool


@dataclass(frozen=True)
class MonthlyUsage:
    period_start: datetime
    period_end: datetime
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal
    completed_calls: int
    unpriced_calls: int
    unknown_calls: int
    pending_calls: int


def _count(value: Any) -> int | None:
    if type(value) is not int or value < 0 or value > _MAX_COUNT:
        return None
    return value


def parse_usage(metadata: dict[str, Any] | None) -> TokenUsage | None:
    """Return None if provider-reported totals or token details are unusable."""
    if metadata is None:
        return None
    input_tokens = _count(metadata.get("input_tokens"))
    output_tokens = _count(metadata.get("output_tokens"))
    total_tokens = _count(metadata.get("total_tokens"))
    if (
        input_tokens is None
        or output_tokens is None
        or total_tokens is None
        or input_tokens + output_tokens != total_tokens
    ):
        return None
    input_details = metadata.get("input_token_details", {})
    output_details = metadata.get("output_token_details", {})
    if not isinstance(input_details, dict) or not isinstance(output_details, dict):
        return None
    if any(_count(value) is None for value in (*input_details.values(), *output_details.values())):
        return None
    cache_read = _count(input_details.get("cache_read", 0))
    cache_creation = _count(input_details.get("cache_creation", 0))
    reasoning = _count(output_details.get("reasoning", 0))
    if (
        cache_read is None
        or cache_creation is None
        or reasoning is None
        or cache_read + cache_creation > input_tokens
        or reasoning > output_tokens
    ):
        return None
    unsupported = any(
        value > 0 and key not in {"cache_read", "cache_creation"}
        for key, value in input_details.items()
    ) or any(value > 0 and key != "reasoning" for key, value in output_details.items())
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cache_read=cache_read,
        cache_creation=cache_creation,
        unsupported_details=unsupported,
    )


def price_usage(usage: TokenUsage, prices: ModelPrices) -> Decimal | None:
    """Return an estimated USD amount, or None when pricing is incomplete."""
    if (
        usage.unsupported_details
        or (usage.cache_read and prices.cache_read_per_million is None)
        or (usage.cache_creation and prices.cache_creation_per_million is None)
    ):
        return None
    with localcontext() as context:
        context.prec = 50
        regular_input = usage.input_tokens - usage.cache_read - usage.cache_creation
        total = Decimal(regular_input) * prices.input_per_million
        total += Decimal(usage.output_tokens) * prices.output_per_million
        if prices.cache_read_per_million is not None:
            total += Decimal(usage.cache_read) * prices.cache_read_per_million
        if prices.cache_creation_per_million is not None:
            total += Decimal(usage.cache_creation) * prices.cache_creation_per_million
        return (total / _MILLION).quantize(_COST_QUANTUM, rounding=ROUND_HALF_EVEN)
