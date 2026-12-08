"""France: ``1 234,56 €`` with a narrow no-break space (U+202F) between thousands."""

from __future__ import annotations

import re

from ledger.locales.base import digits_to_cents, strip_grouping
from ledger.money import group_thousands, split_cents

CODE = "FR"
CURRENCY = "EUR"

_GROUP = "\u202f\u00a0 "
_AMOUNT = re.compile(r"(\d[\d\u202f\u00a0 ]*?)(?:,(\d{1,2}))?(?:[\u00a0 ]?€| EUR)")


def parse_amount(text: str) -> int:
    """``1 234,56 €`` (or ``EUR``) with U+202F, U+00A0 or a space between groups, as cents."""
    match = _AMOUNT.fullmatch(text.strip())
    if not match:
        raise ValueError(f"not a French amount: {text!r}")
    return digits_to_cents(strip_grouping(match.group(1), _GROUP), match.group(2) or "")


def format_amount(cents: int) -> str:
    sign, units, rest = split_cents(cents)
    return f"{sign}{group_thousands(units, chr(0x202F))},{rest:02d}\u00a0€"


def round_gross(cents: int) -> int:
    return cents
