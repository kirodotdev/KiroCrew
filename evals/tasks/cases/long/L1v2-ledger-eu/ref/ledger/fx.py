"""Exchange rates to EUR (``fx/rates.csv``).

Each row gives a currency's EUR value per unit over a range of days, from
``valid_from`` up to, not including, ``valid_until`` (docs/fx.md). Treasury
publishes one row per currency per week; the rows are in date order.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from ledger.money import times

FX_FILE = Path(__file__).resolve().parent.parent / "fx" / "rates.csv"


@dataclass(frozen=True)
class Period:
    currency: str
    valid_from: date
    valid_until: date
    eur_per_unit: Decimal

    def covers(self, day: date) -> bool:
        return self.valid_from <= day < self.valid_until


@lru_cache(maxsize=None)
def periods() -> tuple[Period, ...]:
    with open(FX_FILE, newline="", encoding="utf-8") as handle:
        return tuple(
            Period(
                rec["currency"].strip().upper(),
                date.fromisoformat(rec["valid_from"].strip()),
                date.fromisoformat(rec["valid_until"].strip()),
                Decimal(rec["eur_per_unit"].strip()),
            )
            for rec in csv.DictReader(handle)
        )


def rate(currency: str, day: date) -> Decimal:
    """EUR per unit of *currency* on *day*; 1 for EUR. Raises ValueError when none covers it."""
    if currency == "EUR":
        return Decimal(1)
    covering = [p for p in periods() if p.currency == currency and p.covers(day)]
    if not covering:
        raise ValueError(f"no {currency} rate covers {day}")
    # A correction covers a few days inside a weekly row and holds on them.
    return min(covering, key=lambda p: p.valid_until - p.valid_from).eur_per_unit


def to_eur(cents: int, currency: str, day: date) -> int:
    """*cents* of *currency* on *day* in EUR cents; the sign is kept."""
    if currency == "EUR":
        return cents
    sign = -1 if cents < 0 else 1
    return sign * times(abs(cents), rate(currency, day))
