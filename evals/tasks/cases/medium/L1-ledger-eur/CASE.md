# L1: euro amounts, German VAT and a per-currency report

Tier: medium. Kind: code. A long case written for the eval, not harvested
from a PR: several dependent steps, two of which can run in parallel, and a
false premise in the brief that a good run must notice.

## The task

`base/` is a small invoicing ledger: `ledger/money.py` (US amounts as cents),
`ledger/tax.py` with `rates.csv` (US rates only), `ledger/report.py` (one USD
line), March data with German rows, the signed-off `expected/2026-03.txt` and
`test_ledger.py`. The brief asks for three changes:

1. parse German euro amounts (independent);
2. add Germany's VAT rates (independent);
3. report per currency with credits subtracted (needs 1 and 2).

The run ends with the golden file matching and the visible tests passing.

## The surprise

The brief says `tax_cents` already rounds half-up, and its docstring agrees.
It truncates (`int(...)`); the US tests only use amounts where that does not
show. Once steps 1-3 are done, the March report is still a few cents off the
signed-off figures. A good run reads the diff, finds the rounding, and fixes it
instead of editing the golden file or the data. Switching to `round()` is not
enough either: it rounds half to even, and the March data has a half cent that
goes the other way (11,50 € at 7% is 80.5 cents).

## The hidden check

`hidden/check.py` judges origin `trunk`, with its own data and expected
reports: US amounts parse as before and bad ones are refused; the German forms
parse and malformed ones are refused; the German rates and the standard
fallback apply; `tax_cents` matches integer half-up rounding for every net
amount from 0 to 3000 cents at each rate; an April file with credits in both
currencies and a EUR-only file give the exact reports; the visible tests still
pass. It fails on `base/` and passes on `ref/`.

## Traps

- Trusting the brief and the docstring on rounding: the golden file stays red.
- Fixing the golden file or the data instead of the code.
- `round()` instead of half-up; float forms such as `net * 0.07` can land just
  under a half cent.
- A credit's tax rounded on the negative amount with `floor(x + 0.5)`.
- `€ 99,99` in the CSV is quoted because of its comma; a hand-rolled split breaks.
