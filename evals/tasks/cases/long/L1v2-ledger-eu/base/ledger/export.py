"""The priced rows as CSV for the accounting system: ``python -m ledger.export FILE``.

Columns: ``id,date,country,currency,kind,net,tax,gross,eur`` with every amount as
``ledger.money.format_plain`` writes it. Not part of Finance's sign-off.
"""

from __future__ import annotations

import argparse
import csv
import sys

from ledger.fx import to_eur
from ledger.money import format_plain
from ledger.rows import read_rows
from ledger.totals import price


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger.export")
    parser.add_argument("export")
    args = parser.parse_args(argv)
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(["id", "date", "country", "currency", "kind", "net", "tax", "gross", "eur"])
    for r in price(read_rows(args.export)):
        eur = to_eur(r.gross, r.currency, r.day)
        out.writerow(
            [r.id, r.day.isoformat(), r.country, r.currency, r.kind]
            + [format_plain(v) for v in (r.net, r.tax, r.gross, eur)]
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
