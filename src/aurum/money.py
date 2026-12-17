"""Money handling: integer cents in storage, Decimal for display. Never float arithmetic.

Rules (see docs/FINANCE.md):
- Amounts are stored as integer cents (``int``).
- An input value may have at most 2 decimal places.
  * Text and Decimal values must have at most 2 decimals exactly: "12.345" is rejected.
  * Excel numbers arrive as binary floats, so a cell showing 0.30 can arrive as
    0.30000000000000004. For floats only, a residue below the float noise tolerance is
    treated as storage noise and removed. Anything larger (12.345) is rejected.
  Nothing is ever rounded silently.
- An amount above MAX_ABS_AMOUNT_CENTS is rejected. This keeps every sum far below the
  64-bit integer limit of SQLite (see excel_reader.MAX_EXPENSE_ROWS).
- Percentages are rounded half-up to 2 decimals, only for display.
"""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
MAX_ABS_AMOUNT_CENTS = 10**13  # 100,000,000,000.00 per amount
_MAX_ABS_AMOUNT = Decimal(MAX_ABS_AMOUNT_CENTS).scaleb(-2)
_ABSOLUTE_FLOAT_NOISE = Decimal("0.000001")
_RELATIVE_FLOAT_NOISE = Decimal("1e-14")  # a double has about 15-16 significant digits
_PLAIN_NUMBER = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")  # ASCII digits only


class AmountError(ValueError):
    """Raised when a value cannot be read as a monetary amount."""


def to_decimal(value: object) -> Decimal:
    """Convert a raw cell value to Decimal without going through float arithmetic."""
    if isinstance(value, bool) or value is None:
        raise AmountError(f"not a number: {value!r}")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # repr() gives the shortest string that round-trips, e.g. 4000.0 -> "4000.0".
        return Decimal(repr(value))
    if isinstance(value, str):
        text = value.strip()
        if not _PLAIN_NUMBER.match(text):
            raise AmountError(f"not a plain number (expected e.g. 1234.56): {value!r}")
        return Decimal(text)
    raise AmountError(f"unsupported type {type(value).__name__}: {value!r}")


def parse_amount_cents(value: object) -> int:
    """Read a monetary value and return integer cents. Raises AmountError."""
    amount = to_decimal(value)
    if not amount.is_finite():
        raise AmountError(f"not a finite number: {value!r}")
    if abs(amount) > _MAX_ABS_AMOUNT:
        raise AmountError(f"amount above the accepted limit of {_MAX_ABS_AMOUNT:,}: {value!r}")
    try:
        rounded = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:  # defensive: cannot happen below the limit
        raise AmountError(f"not a usable amount: {value!r}") from exc
    if abs(amount - rounded) > _allowed_residue(value, amount):
        raise AmountError(f"more than 2 decimal places: {value!r}")
    return int(rounded * 100)


def _allowed_residue(value: object, amount: Decimal) -> Decimal:
    """Floats may carry binary storage noise; exact types (text, Decimal, int) may not."""
    if isinstance(value, float):
        return max(_ABSOLUTE_FLOAT_NOISE, abs(amount) * _RELATIVE_FLOAT_NOISE)
    return Decimal(0)


def cents_to_decimal(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2).quantize(CENT)


def format_amount(cents: int) -> str:
    """Format cents as '12,345.67' (English thousands separator, no currency)."""
    return f"{cents_to_decimal(cents):,.2f}"


def format_money(cents: int, currency: str) -> str:
    return f"{format_amount(cents)} {currency}"


def utilization_percent(spent_cents: int, budget_cents: int) -> Decimal | None:
    """Spent / budget as a percentage rounded half-up to 2 decimals.

    Returns None when the budget is zero: the rate is not computable.
    """
    if budget_cents == 0:
        return None
    ratio = Decimal(spent_cents) * 100 / Decimal(budget_cents)
    return ratio.quantize(CENT, rounding=ROUND_HALF_UP)


def format_percent(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value:.2f}%"
