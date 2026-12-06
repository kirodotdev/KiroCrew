"""Germany: ``1.234,56 €``."""

from __future__ import annotations

import re

from ledger.locales.base import digits_to_cents, strip_grouping
from ledger.money import group_thousands, split_cents

CODE = "DE"
CURRENCY = "EUR"

_NUMBER = r"(\d[\d.]*)(?:,(\d{1,2}))?"
_AMOUNT = re.compile(rf"€ ?{_NUMBER}|{_NUMBER} ?(?:€|EUR)")


def parse_amount(text: str) -> int:
    """``1.234,56 €``, ``€ 1.234,56``, ``1234,56€``, ``12,5 €`` or ``1.234,56 EUR`` as cents."""
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        raise ValueError(f"not a German amount: {text!r}")
    units, decimals = (match.group(1), match.group(2)) if match.group(1) else match.group(3, 4)
    return digits_to_cents(strip_grouping(units, "."), decimals or "")


def format_amount(cents: int) -> str:
    sign, units, rest = split_cents(cents)
    return f"{sign}{group_thousands(units, '.')},{rest:02d} €"


def round_gross(cents: int) -> int:
    return cents
