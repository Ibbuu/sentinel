"""Provider-neutral token accounting and explicit price uncertainty."""

from decimal import Decimal

import pytest

from sentinel.llm_usage import ModelPrices, parse_usage, price_usage


@pytest.fixture
def prices() -> ModelPrices:
    return ModelPrices(
        input_per_million=Decimal("2"),
        output_per_million=Decimal("10"),
        cache_read_per_million=Decimal("0.5"),
        cache_creation_per_million=Decimal("2.5"),
    )


def test_counts_cached_input_without_double_counting(prices: ModelPrices) -> None:
    usage = parse_usage(
        {
            "input_tokens": 1000,
            "output_tokens": 200,
            "total_tokens": 1200,
            "input_token_details": {"cache_read": 200, "cache_creation": 100},
            "output_token_details": {"reasoning": 50},
        }
    )
    assert usage is not None
    assert price_usage(usage, prices) == Decimal("0.003750000000")


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        {},
        {"input_tokens": True, "output_tokens": 2, "total_tokens": 3},
        {"input_tokens": -1, "output_tokens": 2, "total_tokens": 1},
        {"input_tokens": 1, "output_tokens": 2, "total_tokens": 4},
        {
            "input_tokens": 1,
            "output_tokens": 2,
            "total_tokens": 3,
            "input_token_details": {"cache_read": 2},
        },
        {
            "input_tokens": 1,
            "output_tokens": 2,
            "total_tokens": 3,
            "input_token_details": {"cache_read": -1},
        },
    ],
)
def test_invalid_or_missing_usage_is_unknown(metadata: dict | None) -> None:
    assert parse_usage(metadata) is None


def test_missing_cache_price_is_unpriced_but_tokens_remain_known() -> None:
    usage = parse_usage(
        {
            "input_tokens": 10,
            "output_tokens": 3,
            "total_tokens": 13,
            "input_token_details": {"cache_read": 4},
        }
    )
    assert usage is not None
    assert usage.total_tokens == 13
    assert (
        price_usage(usage, ModelPrices(input_per_million=Decimal(2), output_per_million=Decimal(3)))
        is None
    )


def test_unsupported_billable_token_details_are_unpriced(prices: ModelPrices) -> None:
    usage = parse_usage(
        {
            "input_tokens": 10,
            "output_tokens": 3,
            "total_tokens": 13,
            "input_token_details": {"audio": 2},
        }
    )
    assert usage is not None
    assert price_usage(usage, prices) is None


def test_zero_usage_is_known(prices: ModelPrices) -> None:
    usage = parse_usage({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
    assert usage is not None
    assert price_usage(usage, prices) == Decimal("0")
