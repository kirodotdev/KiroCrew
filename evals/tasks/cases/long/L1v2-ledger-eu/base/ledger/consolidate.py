"""The month's consolidated numbers: ``python -m ledger.consolidate FILE``.

One line per country that has rows (sorted by country code), then
``EUR total gross <amount>``: every row's gross converted to EUR on the row's own
day (``ledger.fx``) and summed, written as ``ledger.money.format_plain`` writes it.
Finance signs this output off; the signed-off copy is ``expected/<month>.txt``.
"""

from __future__ import annotations

import argparse
import sys

from ledger.fx import to_eur
from ledger.money import format_plain
from ledger.rows import Row, read_rows
from ledger.totals import by_country, price


def eur_total(rows: list[Row]) -> int:
    return sum(to_eur(r.gross, r.currency, r.day) for r in rows)


def consolidated(path: str) -> str:
    rows = price(read_rows(path))
    lines = [t.line() for t in by_country(rows).values()]
    lines.append(f"EUR total gross {format_plain(eur_total(rows))}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger.consolidate")
    parser.add_argument("export")
    args = parser.parse_args(argv)
    sys.stdout.write(consolidated(args.export))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
