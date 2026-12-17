from decimal import Decimal

import pytest

from aurum.money import (
    AmountError,
    format_amount,
    format_percent,
    parse_amount_cents,
    utilization_percent,
)


@pytest.mark.parametrize(
    ("raw", "cents"),
    [
        (4000, 400_000),
        (4000.0, 400_000),
        (Decimal("3500.00"), 350_000),
        ("1234.56", 123_456),
        (" 12.5 ", 1_250),
        (0.1 + 0.2, 30),  # binary float noise from Excel is removed, not rounded blindly
        (-15.25, -1_525),
    ],
)
def test_parse_amount_cents_accepts_plain_amounts(raw, cents):
    assert parse_amount_cents(raw) == cents


@pytest.mark.parametrize("raw", ["N/A", "", None, True, "1,234.56", "12.345", 12.345, "1e3"])
def test_parse_amount_cents_rejects_ambiguous_values(raw):
    with pytest.raises(AmountError):
        parse_amount_cents(raw)


def test_utilization_is_rounded_half_up_to_two_decimals():
    assert utilization_percent(1_300_000, 1_500_000) == Decimal("86.67")
    assert utilization_percent(750_000, 1_000_000) == Decimal("75.00")
    assert utilization_percent(1, 8) == Decimal("12.50")  # 12.5 exactly
    assert utilization_percent(1, 16) == Decimal("6.25")
    assert utilization_percent(1, 3) == Decimal("33.33")


def test_utilization_with_zero_budget_is_not_computable():
    assert utilization_percent(0, 0) is None
    assert utilization_percent(500, 0) is None
    assert format_percent(None) == "n/a"


def test_format_amount_uses_two_decimals_and_thousands_separator():
    assert format_amount(1_500_000) == "15,000.00"
    assert format_amount(-50_000) == "-500.00"
    assert format_amount(5) == "0.05"


@pytest.mark.parametrize(
    "raw",
    [1e30, "999999999999999999999999999", Decimal("1E+40"), 100_000_000_000.01],
)
def test_amounts_above_the_limit_are_rejected_not_crashing(raw):
    with pytest.raises(AmountError):
        parse_amount_cents(raw)


def test_largest_accepted_amount():
    assert parse_amount_cents("100000000000.00") == 10**13


@pytest.mark.parametrize("raw", ["0.300000000000000004", Decimal("1.001"), "١٢٣"])
def test_exact_types_are_never_rounded_and_digits_must_be_ascii(raw):
    with pytest.raises(AmountError):
        parse_amount_cents(raw)


def test_large_float_with_storage_noise_is_accepted():
    assert parse_amount_cents(123_456_789.12) == 12_345_678_912
    assert parse_amount_cents(0.1 * 3) == 30
