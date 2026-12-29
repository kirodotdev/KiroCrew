"""Switzerland: ``CHF 1'234.55``; invoices are rounded to 5 Rappen."""

from __future__ import annotations

import re

from ledger.locales.base import digits_to_cents, strip_grouping
from ledger.money import group_thousands, split_cents

CODE = "CH"
CURRENCY = "CHF"

_NUMBER = r"(\d[\d'’]*)(?:\.(\d{1,2}))?"
_AMOUNT = re.compile(rf"CHF ?{_NUMBER}|{_NUMBER} CHF")


def parse_amount(text: str) -> int:
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        raise ValueError(f"not a Swiss amount: {text!r}")
    units, decimals = match.group(1, 2) if match.group(1) else match.group(3, 4)
    return digits_to_cents(strip_grouping(units, "'’"), decimals or "")


def format_amount(cents: int) -> str:
    sign, units, rest = split_cents(cents)
    return f"CHF {sign}{group_thousands(units, chr(39))}.{rest:02d}"


def round_gross(cents: int) -> int:
    """To the nearest 5 Rappen: remainders 1-2 go down, 3-4 go up."""
    return (cents + 2) // 5 * 5
