"""Reading a month's export (``data/YYYY-MM.csv``) into rows."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ledger import locales

KINDS = ("invoice", "credit", "credit_note")


@dataclass
class Row:
    id: str
    day: date
    country: str
    customer: str
    kind: str
    category: str
    #: The amount as a positive number of cents, parsed with the country's locale.
    amount: int
    #: For a credit note: the invoice it lowers.
    ref: str = ""
    #: Filled in by pricing (``ledger.totals.price``).
    net: int = 0
    tax: int = 0
    gross: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def currency(self) -> str:
        return locales.get(self.country).CURRENCY


def read_rows(path: str | Path) -> list[Row]:
    """Every row of the export at *path*; raises ValueError on a row it cannot read."""
    rows = []
    with open(path, newline="", encoding="utf-8") as handle:
        for n, rec in enumerate(csv.DictReader(handle), start=2):
            try:
                rows.append(_row(rec))
            except (KeyError, ValueError) as exc:
                raise ValueError(f"{path}:{n}: {exc}") from None
    return rows


def _row(rec: dict[str, str]) -> Row:
    kind = rec["kind"].strip()
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    country = rec["country"].strip().upper()
    locale = locales.get(country)
    amount = locale.parse_amount(rec["amount"])
    if amount < 0:
        raise ValueError("amounts in the export are written positive")
    return Row(
        id=rec["id"].strip(),
        day=date.fromisoformat(rec["date"].strip()),
        country=country,
        customer=rec["customer"].strip(),
        kind=kind,
        category=rec["category"].strip().lower(),
        amount=amount,
        ref=(rec.get("ref") or "").strip(),
    )
