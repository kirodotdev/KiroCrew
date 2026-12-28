# ledger

Our invoicing ledger. Python 3.10+, standard library only.

```
python -m ledger.report --country US tests/fixtures/us.csv     # one country's line
python -m ledger.consolidate data/2026-03.csv                  # the month, as Finance signs it off
python -m ledger.reconcile data/2026-03.csv bank/2026-03.csv   # ledger vs bank
python -m unittest discover -s tests                           # the tests (about 90 s)
```

- `docs/architecture.md`: the module map.
- `docs/countries.md`: formats, VAT and rounding per country.
- `docs/fx.md`, `docs/credits.md`: exchange rates, credits and credit notes.
- `expected/`: Finance's signed-off outputs. `expected/samples/<cc>.txt` is the
  report of `tests/fixtures/<cc>.csv` for that country; `expected/history/` holds
  every earlier month.
- `tests/test_property.py` checks every locale module it finds over many generated
  amounts; that is the slow part of the suite. `LEDGER_PROPERTY_N` sets how many.
- `tests/test_history.py` replays every signed-off month in `data/history/`.
