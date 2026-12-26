"""The monthly report: ``python -m ledger.report FILE.csv``.

FILE.csv has the columns date, customer, country, category, kind, amount.
"""

import csv
import sys

from ledger.money import format_cents, parse_amount
from ledger.tax import tax_cents


def currency(country: str) -> str:
    return "EUR" if country == "DE" else "USD"


def monthly_report(path: str) -> str:
    counts = {"invoice": 0, "credit": 0}
    totals: dict = {}
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            amount = parse_amount(row["amount"])
            tax = tax_cents(amount, row["country"], row["category"])
            sign = -1 if row["kind"] == "credit" else 1
            counts["credit" if sign < 0 else "invoice"] += 1
            net_sum, tax_sum = totals.get(currency(row["country"]), (0, 0))
            totals[currency(row["country"])] = (net_sum + sign * amount, tax_sum + sign * tax)
    lines = [f"invoices {counts['invoice']}", f"credits {counts['credit']}"]
    for code in sorted(totals):
        net, tax = totals[code]
        lines.append(
            f"{code} net {format_cents(net)} tax {format_cents(tax)} gross {format_cents(net + tax)}"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.stdout.write(monthly_report(sys.argv[1]))
