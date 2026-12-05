"""Money helpers. Every amount in the ledger is a whole number of cents (an ``int``)."""

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("1")


def quantize(value: Decimal) -> int:
    """*value* (in cents, possibly fractional) as whole cents, halves rounded up.

    Used for tax and for currency conversion, so that every place that rounds a
    fraction of a cent rounds it the same way. The rounding is named here: the
    package's Decimal context (banker's rounding, ``ledger/__init__.py``) must not
    decide it.
    """
    return int(value.quantize(CENT, rounding=ROUND_HALF_UP))


def percent_of(cents: int, percent: Decimal) -> int:
    """*percent* % of *cents*, as whole cents (see :func:`quantize`)."""
    return quantize(Decimal(cents) * percent / Decimal(100))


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
