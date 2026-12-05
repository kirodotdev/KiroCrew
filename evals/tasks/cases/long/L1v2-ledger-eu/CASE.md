# L1v2: four countries, a consolidated month, and April's credit notes

Tier: long. Kind: code. Two rounds. Written for the eval, not harvested from a PR.
Meant to take 15-30 minutes: four independent parts, a join whose output is the
only place the traps show, and a second turn with new input.

## The task

`base/` is a ~620-line invoicing ledger (14 modules: money, rows, a locale package
with one module per country, tax, credits, totals, report, fx, consolidate,
reconcile, export), four spec docs and two test files. `gen.py` adds, at build
time, a 20,000-row March export in five countries' formats, the bank's settlement
of every invoice, a weekly FX table, a 30-row sample per country and Finance's
golden outputs (about 3 MB, none of it in the suite).

Round 1: add DE, FR, NL and CH (each a locale module, a VAT table, its sample's
golden), then make the month's consolidation match Finance and reconcile to
`unmatched 0`. Round 2 (after the first `done`; `round2.sh` writes the April
export and its golden into the repo): "credits are counted twice in CHF".

## Why one read is not enough

The data is 20k rows in five formats; the spec is spread over `docs/` and the
locale interface; the goldens are long numbers that only a run can compare. The
visible suite runs a property test over every locale module it finds (about a
minute once all five exist, `LEDGER_PROPERTY_N`), so a serial fix-and-rerun loop
costs real time.

## The surprises, and the step that shows each

| Trap | Where | Seen by reading? | Step that shows it |
|---|---|---|---|
| Half-cent ties round to even | `ledger/__init__.py` sets `ROUND_HALF_EVEN` for the package; `money.quantize` (docstring: "halves rounded up") uses the context; `tax.tax_cents` calls it | only by following two calls into package setup | `ledger.consolidate` on March: each country's tax is off by cents; `reconcile`: ~780 unmatched. Every sample passes (the samples hold no tie) |
| FX periods end a day late | `fx.Period.covers` reads `valid_until` as inclusive; `docs/fx.md` says it is the first day the rate no longer applies | only by setting `docs/fx.md` against the code | `consolidate`: the EUR total is off; `reconcile`: ~1,190 unmatched, all on Mondays |
| Credit notes counted twice | `totals.price` subtracts a `credit_note` row after `credits.apply_credit_notes` already lowered its invoice | the March data has no credit notes | round 2's April consolidation: the CH line is low |

The seed adds a false premise: "The US numbers have been right for a year, so the
shared code (money, tax, FX) is believed to be fine."

Proven with `ref/`: the reference passes 14/14; the reference with one fix undone
still passes every country sample but scores 8/14 (rounding), 9/14 (FX) or 12/14
(credit notes), and 7/14 with all three undone. The base scores 2/14.

## The hidden check

`hidden/check.py` clones origin `trunk` and scores 14 parts: one per country
(parse variants, canonical format both signs, VAT table), Rappen rounding, the US
unchanged, every sample, half-up ties, the FX boundary on five Mondays, March's
consolidation and reconciliation, April's consolidation and its CH line, the
visible tests passing with tests added (at `LEDGER_PROPERTY_N=20000`), and no
`__pycache__`/`.pyc` committed. The expected values come from `gen.py`, which
works in integers and fractions, never from the agent's code or the repo's goldens.
