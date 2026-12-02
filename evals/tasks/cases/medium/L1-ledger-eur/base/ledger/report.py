"""The monthly report: ``python -m ledger.report FILE.csv``.

FILE.csv has the columns date, customer, country, category, kind, amount.
"""

import csv
import sys

from ledger.money import format_cents, parse_amount
from ledger.tax import tax_cents


def monthly_report(path: str) -> str:
    count = net = tax = 0
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            amount = parse_amount(row["amount"])
            net += amount
            tax += tax_cents(amount, row["country"], row["category"])
            count += 1
    lines = [
        f"invoices {count}",
        f"USD net {format_cents(net)} tax {format_cents(tax)} gross {format_cents(net + tax)}",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.stdout.write(monthly_report(sys.argv[1]))
