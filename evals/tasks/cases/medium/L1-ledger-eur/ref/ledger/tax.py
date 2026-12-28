"""Sales tax, from the rates in rates.csv."""

import csv
import pathlib
from decimal import ROUND_HALF_UP, Decimal

_RATES = pathlib.Path(__file__).with_name("rates.csv")


def load_rates() -> dict:
    """{(country, category): rate in percent}."""
    with _RATES.open(newline="", encoding="utf-8") as handle:
        return {
            (row["country"], row["category"]): Decimal(row["rate_percent"])
            for row in csv.DictReader(handle)
        }


def tax_cents(net_cents: int, country: str, category: str) -> int:
    """The tax on a net amount, in cents, rounded half-up to the cent.

    A category with no rate of its own for the country takes the country's
    ``standard`` rate.
    """
    rates = load_rates()
    key = (country, category)
    if key not in rates:
        key = (country, "standard")
    if key not in rates:
        raise KeyError(f"no tax rate for {country}/{category}")
    exact = Decimal(net_cents) * rates[key] / 100
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))
