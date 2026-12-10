"""VAT: each country's rates (``rates/<cc>.csv``) and the tax on one row."""

from __future__ import annotations

import csv
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from ledger.money import percent_of

RATES_DIR = Path(__file__).resolve().parent.parent / "rates"


@lru_cache(maxsize=None)
def rates(country: str) -> dict[str, Decimal]:
    """``{category: percent}`` from ``rates/<cc>.csv``; it must have a ``standard`` row."""
    path = RATES_DIR / f"{country.lower()}.csv"
    if not path.is_file():
        raise ValueError(f"no VAT rates for country {country!r} ({path.name} is missing)")
    table: dict[str, Decimal] = {}
    with open(path, newline="", encoding="utf-8") as handle:
        for rec in csv.DictReader(handle):
            table[rec["category"].strip().lower()] = Decimal(rec["percent"].strip())
    if "standard" not in table:
        raise ValueError(f"{path.name} has no standard rate")
    return table


def rate_percent(country: str, category: str) -> Decimal:
    """The VAT percent for *category* in *country*; a category not listed takes standard."""
    table = rates(country)
    return table.get(category.lower(), table["standard"])


def tax_cents(net: int, percent: Decimal) -> int:
    """VAT on a positive *net* (cents) at *percent*, rounded half-up to the cent."""
    if net < 0:
        raise ValueError("tax_cents takes a positive net")
    return percent_of(net, percent)
