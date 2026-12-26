"""VAT: each country's rates (``rates/<cc>.csv``) and the tax on one row."""

from __future__ import annotations

import csv
from datetime import date
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from ledger.money import percent_of, quantize

RATES_DIR = Path(__file__).resolve().parent.parent / "rates"
DE_GROSS_FROM = date(2026, 4, 1)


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


def tax_cents(net: int, percent: Decimal, rounding: str = ROUND_HALF_EVEN) -> int:
    """Tax on a positive *net* (cents) at *percent*, rounded to the cent."""
    if net < 0:
        raise ValueError("tax_cents takes a positive net")
    return percent_of(net, percent, rounding)


def rounding_for(country: str) -> str:
    """US sales tax rounds halves to even, as every signed-off month did; EU VAT half-up."""
    return ROUND_HALF_EVEN if country == "US" else ROUND_HALF_UP


def split(country: str, category: str, day: date, amount: int) -> tuple[int, int]:
    """``(net, tax)`` of a positive amount as the export writes it.

    From ``DE_GROSS_FROM`` a German amount is its gross (VAT included): the net is
    the amount times 100 / (100 + rate), rounded half-up, and the tax is the rest.
    """
    percent = rate_percent(country, category)
    if country == "DE" and day >= DE_GROSS_FROM:
        net = quantize(Decimal(amount) * 100 / (100 + percent), ROUND_HALF_UP)
        return net, amount - net
    return amount, tax_cents(amount, percent, rounding_for(country))
