"""One country's numbers for an export: ``python -m ledger.report --country US FILE``.

Prints that country's line (see ``CountryTotals.line``), or nothing when the export
has no row for it. Finance checks each country's sample against
``expected/samples/<cc>.txt``.
"""

from __future__ import annotations

import argparse
import sys

from ledger.rows import read_rows
from ledger.totals import by_country, price


def country_report(path: str, country: str) -> str:
    rows = [r for r in read_rows(path) if r.country == country.upper()]
    totals = by_country(price(rows))
    return "".join(t.line() + "\n" for t in totals.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger.report")
    parser.add_argument("--country", required=True)
    parser.add_argument("export")
    args = parser.parse_args(argv)
    sys.stdout.write(country_report(args.export, args.country))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
