# Exchange rates

`fx/rates.csv` is Treasury's table, one row per currency per week:

```
currency,valid_from,valid_until,eur_per_unit
USD,2026-03-02,2026-03-09,0.9174
```

- `eur_per_unit`: euros for one unit of the currency, four decimals.
- `valid_from`: the first day the rate applies.
- `valid_until`: the first day it no longer applies (Treasury's convention: the next
  row starts that day). So the row above covers 2 to 8 March.
- A row's own day decides its rate (`date` in the export), not the day we run.
- Treasury sometimes corrects a rate for a few days of a week. It adds a row for
  just those days; on those days the correction is the rate.

Converting an amount: amount times `eur_per_unit`, rounded to the cent, row by row.
The bank settles every invoice at that value, which is what
`python -m ledger.reconcile` checks.
