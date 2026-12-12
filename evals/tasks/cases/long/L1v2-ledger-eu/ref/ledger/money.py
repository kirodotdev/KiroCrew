"""Money helpers. Every amount in the ledger is a whole number of cents (an ``int``)."""

from decimal import ROUND_HALF_EVEN, Decimal

CENT = Decimal("1")


def quantize(value: Decimal, rounding: str = ROUND_HALF_EVEN) -> int:
    """*value* (in cents, possibly fractional) as whole cents, halves to even.

    Used for currency conversion and US sales tax, which every signed-off month was
    worked out with. EU VAT passes ``ROUND_HALF_UP`` (docs/countries.md).
    """
    return int(value.quantize(CENT, rounding=rounding))


def percent_of(cents: int, percent: Decimal, rounding: str = ROUND_HALF_EVEN) -> int:
    """*percent* % of *cents*, as whole cents (see :func:`quantize`)."""
    return quantize(Decimal(cents) * percent / Decimal(100), rounding)


def times(cents: int, factor: Decimal) -> int:
    """*cents* times *factor*, as whole cents (see :func:`quantize`)."""
    return quantize(Decimal(cents) * factor)


def format_plain(cents: int) -> str:
    """``-1234.56`` style: a sign, whole units, a dot, two decimals; no grouping."""
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    return f"{sign}{units}.{rest:02d}"


def group_thousands(units: int, sep: str) -> str:
    """*units* (not negative) with *sep* between each group of three digits."""
    return f"{units:,}".replace(",", sep)


def split_cents(cents: int) -> tuple[str, int, int]:
    """``(sign, whole units, cents)`` of an amount, the sign ``"-"`` or ``""``."""
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    return sign, units, rest
