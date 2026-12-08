# Architecture

```
data/<month>.csv  ->  ledger.rows.read_rows      (parse every amount with its country's locale)
                  ->  ledger.totals.price        (credit notes, tax, gross per row)
                  ->  ledger.totals.by_country   (one line per country)
                  ->  ledger.consolidate         (+ EUR total via ledger.fx)
                  ->  ledger.reconcile           (vs bank/<month>.csv)
```

| Module | Job |
|---|---|
| `ledger/money.py` | cents helpers: rounding, percent, plain format, grouping |
| `ledger/rows.py` | the export's columns, `Row`, `read_rows` |
| `ledger/locales/` | one module per country: parse, format, gross rounding (`base.py`) |
| `ledger/tax.py` | `rates/<cc>.csv`, `rate_percent`, `tax_cents` |
| `ledger/credits.py` | credit notes (docs/credits.md) |
| `ledger/totals.py` | pricing and per-country totals |
| `ledger/report.py` | one country's line for a file (`--country`) |
| `ledger/fx.py` | `fx/rates.csv` (docs/fx.md) |
| `ledger/consolidate.py` | the month's signed-off output |
| `ledger/reconcile.py` | ledger vs bank statement |
| `ledger/export.py` | priced rows as CSV |

The export's columns: `id,date,country,customer,kind,category,amount,ref`, where
`kind` is `invoice`, `credit` or `credit_note` and `ref` is set on credit notes only.
Each row is one document, and its `id` names it.

US rows come from our own billing system. From March 2026 the other countries' rows
come through the EU billing connector and are merged into the same export.

`data/history/` holds every month Finance signed off before March 2026 (US only), and
`expected/history/` what `ledger.consolidate` printed for each; `tests/test_history.py`
replays them.
