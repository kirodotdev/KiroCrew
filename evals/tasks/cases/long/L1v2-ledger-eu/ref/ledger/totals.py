"""Pricing rows and totalling them per country."""

from __future__ import annotations

from dataclasses import dataclass

from ledger import locales
from ledger.credits import apply_credit_notes, is_credit
from ledger.rows import Row
from ledger.tax import rate_percent, tax_cents


def price(rows: list[Row]) -> list[Row]:
    """Fill in each row's signed ``net``, ``tax`` and ``gross`` (cents, local currency).

    Credit notes are applied first and then count zero. An invoice counts plus; a
    credit counts minus its amount and minus the tax that amount would carry as an
    invoice. The gross is net plus tax as the country invoices it (``round_gross``).
    """
    apply_credit_notes(rows)
    for row in rows:
        if row.kind == "credit_note":
            # Already inside the invoice it lowered (docs/credits.md): counting it
            # here as well would take the money back twice.
            row.net = row.tax = row.gross = 0
            continue
        locale = locales.get(row.country)
        tax = tax_cents(row.amount, rate_percent(row.country, row.category))
        gross = locale.round_gross(row.amount + tax)
        sign = -1 if is_credit(row) else 1
        row.net, row.tax, row.gross = sign * row.amount, sign * tax, sign * gross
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
