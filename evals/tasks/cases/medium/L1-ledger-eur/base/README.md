# ledger

Monthly invoice totals.

- `ledger/money.py`: amounts as whole cents.
- `ledger/tax.py` and `ledger/rates.csv`: sales tax by country and category.
- `ledger/report.py`: `python -m ledger.report data/2026-03.csv` prints the month's report.
- `expected/2026-03.txt`: what finance signed off for March.

Run the tests with `python test_ledger.py`.
