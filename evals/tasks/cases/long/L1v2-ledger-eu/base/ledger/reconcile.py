"""Match the ledger against the bank: ``python -m ledger.reconcile EXPORT STATEMENT``.

The bank statement (``bank/<month>.csv``: ``date,reference,amount_eur``) holds one
settlement per invoice, in EUR. Each invoice's gross, converted to EUR on its own
day, must equal its settlement to the cent. Prints ``matched <n> unmatched <m>``,
then one line per mismatch: ``<id> ledger <eur> bank <eur>`` (``-`` when a side has
none). Exit status 1 when anything is unmatched.
"""

from __future__ import annotations

import argparse
import csv
import sys

from ledger.fx import to_eur
from ledger.money import format_plain
from ledger.rows import read_rows
from ledger.totals import price


def read_statement(path: str) -> dict[str, int]:
    out: dict[str, int] = {}
    with open(path, newline="", encoding="utf-8") as handle:
        for rec in csv.DictReader(handle):
            units, _, cents = rec["amount_eur"].strip().partition(".")
            sign = -1 if units.startswith("-") else 1
            out[rec["reference"].strip()] = sign * (abs(int(units)) * 100 + int(cents or 0))
    return out


def reconcile(export: str, statement: str) -> tuple[int, list[str]]:
    rows = [r for r in price(read_rows(export)) if r.kind == "invoice"]
    bank = read_statement(statement)
    matched, problems = 0, []
    for row in rows:
        ours = to_eur(row.gross, row.currency, row.day)
        theirs = bank.pop(row.id, None)
        if theirs == ours:
            matched += 1
        else:
            shown = "-" if theirs is None else format_plain(theirs)
            problems.append(f"{row.id} ledger {format_plain(ours)} bank {shown}")
    problems += [f"{ref} ledger - bank {format_plain(v)}" for ref, v in sorted(bank.items())]
    return matched, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger.reconcile")
    parser.add_argument("export")
    parser.add_argument("statement")
    args = parser.parse_args(argv)
    matched, problems = reconcile(args.export, args.statement)
    print(f"matched {matched} unmatched {len(problems)}")
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
