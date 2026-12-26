"""United States: ``$1,234.56``."""

from __future__ import annotations

import re

from ledger.locales.base import digits_to_cents, strip_grouping
from ledger.money import group_thousands, split_cents

CODE = "US"
CURRENCY = "USD"

_AMOUNT = re.compile(r"\$?(\d[\d,]*)(?:\.(\d{1,2}))?")


def parse_amount(text: str) -> int:
    """``$1,234.56``, ``1,234.56``, ``1234.5`` or ``$12`` as cents."""
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        raise ValueError(f"not a US amount: {text!r}")
    return digits_to_cents(strip_grouping(match.group(1), ","), match.group(2) or "")


def format_amount(cents: int) -> str:
    """``$1,234.56``; a negative amount is ``-$1,234.56``."""
    sign, units, rest = split_cents(cents)
    return f"{sign}${group_thousands(units, ',')}.{rest:02d}"


def round_gross(cents: int) -> int:
    return cents
