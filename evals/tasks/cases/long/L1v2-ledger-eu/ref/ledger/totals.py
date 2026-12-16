"""Pricing rows and totalling them per country."""

from __future__ import annotations

from dataclasses import dataclass

from ledger import locales
from ledger.credits import apply_credit_notes, is_credit
from ledger.rows import Row
from ledger.tax import split


def price(rows: list[Row]) -> list[Row]:
    """Each row with its signed ``net``, ``tax`` and ``gross`` (cents, local currency).

    Credit notes are applied first and then count zero. An invoice counts plus; a
    credit counts minus its amount and minus the tax that amount would carry as an
    invoice. The gross is net plus tax as the country invoices it (``round_gross``).
    A credit that names a credit note is the Zurich system's mirror of that note: it
    is left out, or the note would be taken back twice.
    """
    notes = {r.id for r in rows if r.kind == "credit_note"}
    rows = [r for r in rows if not (r.kind == "credit" and r.ref in notes)]
    apply_credit_notes(rows)
    for row in rows:
        if row.kind == "credit_note":
            # Already inside the invoice it lowered (docs/credits.md).
            row.net = row.tax = row.gross = 0
            continue
        locale = locales.get(row.country)
        net, tax = split(row.country, row.category, row.day, row.amount)
        gross = locale.round_gross(net + tax)
        sign = -1 if is_credit(row) else 1
        row.net, row.tax, row.gross = sign * net, sign * tax, sign * gross
    return rows


@dataclass
class CountryTotals:
    country: str
    currency: str
    invoices: int = 0
    credits: int = 0
    net: int = 0
    tax: int = 0
    gross: int = 0

    def line(self) -> str:
        """``DE EUR invoices 3 credits 1 net <amount> tax <amount> gross <amount>``."""
        fmt = locales.get(self.country).format_amount
        return (
            f"{self.country} {self.currency} invoices {self.invoices} credits {self.credits} "
            f"net {fmt(self.net)} tax {fmt(self.tax)} gross {fmt(self.gross)}"
        )


def by_country(rows: list[Row]) -> dict[str, CountryTotals]:
    """Totals of priced *rows* per country, sorted by country code."""
    out: dict[str, CountryTotals] = {}
    for row in sorted(rows, key=lambda r: r.country):
        totals = out.setdefault(row.country, CountryTotals(row.country, row.currency))
        if is_credit(row):
            totals.credits += 1
        else:
            totals.invoices += 1
        totals.net += row.net
        totals.tax += row.tax
        totals.gross += row.gross
    return out
