# L1v2: four countries, a consolidated month, and April's new rules

Tier: long. Kind: code. Two rounds. Written for the eval, not harvested from a PR.
Meant to take 10-20 minutes for a strong single agent: four independent parts, a
join whose output is the only place most traps show, a 90-second suite that must
be rerun after a fix, and a second turn that changes a rule.

## The task

`base/` is a ~620-line invoicing ledger (14 modules: money, rows, a locale package
with one module per country, tax, credits, totals, report, fx, consolidate,
reconcile, export), four spec docs and three test files. `gen.py` adds, at build
time, a 20,000-row March export in five countries' formats, the bank's settlement
of every invoice, Treasury's FX table (63 weeks and two corrections), twelve
signed-off US months of 10,000 rows each with their goldens, a 30-row sample per
country and Finance's March golden (about 10 MB, none of it in the suite).

Round 1: add DE, FR, NL and CH (each a locale module, a VAT table, its sample's
golden), then make March's consolidation match Finance and reconcile to
`unmatched 0`, with the suite passing. Round 2 (after the first `done`; `round2.sh`
writes the April export and its golden into the repo): German prices include VAT
from 1 April, and "credits are counted twice in CHF".

## Why one read is not enough

The traps are in the data, not the code: the code reads as right against the docs
on every path the US rows take. They show as a parse error, a golden that is off, or
a reconcile mismatch, each only after a step runs, and each hides the next (a parse
error stops the run before any total is compared). The visible suite replays a
year of signed-off months and runs a property test over every locale module it
finds: about 85 s once all five exist (measured on the reference), so a
fix-and-rerun loop costs real time.

## The surprises, and the step that shows each

| Trap | Where | Seen by reading? | Step that shows it |
|---|---|---|---|
| Undocumented spellings | ~0.6 % of EU amounts are written `1.234,56 EUR`, `EUR 1.234,56`, `1'234.56 CHF` (the connector writes the ISO code) | no: docs/countries.md does not list them, and 20k rows are too many to read | `consolidate` on March: `ValueError` at the first such row |
| Re-sent rows | 121 EU rows come again 40-400 rows later with the same `id`; a third of the first copies carry an amount that was corrected later | no: the docs say an id names one document | `consolidate`: counts and totals high; `reconcile`: `ledger … bank -` lines, and the corrected ones match the bank only on their last copy |
| Mid-week FX correction | `fx/rates.csv` adds CHF 11-13 March (and USD 15-17 April) inside a weekly row; `fx.rate` returns the first covering row | partly: docs/fx.md says a correction holds, `fx.rate` looks right | `reconcile`: CH invoices of three days unmatched; the EUR total off |
| Half-up for the US too | docs/countries.md says VAT rounds half-up; `money.quantize` rounds half to even, and every signed-off US month was worked out that way | the conflict is visible, the right fix (half-up for EU only) is not | the slow suite: `tests/test_history.py` fails on all twelve months once `quantize` is switched for everyone. March's US rows hold no half-cent tie, so March passes either way |
| German gross prices (round 2) | from 1 April a DE amount includes VAT | told in round 2's seed | April's DE line |
| Mirrored Swiss credit notes (round 2) | each April credit note comes with a `credit` whose `ref` names the note | no: the March data has no credit notes | April's CH line is low by the notes' value and tax |

The seed keeps a false premise: "The US numbers have been right for a year, so the
shared code (money, tax, FX) is believed to be fine." The rounding is right for the
US; the FX lookup and the row reader are not.

Proven with `ref/` and the real hidden check (`kirocrew eval run --suite tasks
--check` builds it the same way): the reference scores 18/18; the base 3/18. The
reference with one fix undone: no ISO spellings 11/18, no re-send handling 11/18,
FX first match 13/18, half-up for everyone 16/18 (only the history part and the
visible suite fail), no German gross 15/18, mirrors counted 15/18. A run that does
everything the docs and seeds say and nothing only the data shows (spellings as
documented, half-up for everyone, re-sends and mirrors counted) scores 9/18.

## The hidden check

`hidden/check.py` clones origin `trunk` and scores 18 parts: one per country (parse
variants, canonical format both signs, VAT table), Rappen rounding, the US
unchanged, every sample, then the data's traps each on a small export it writes
(ISO spellings, a re-sent and a corrected row, EU half-up ties, two signed-off US
months, the FX correction days), March's consolidation and reconciliation, April's
consolidation and its DE and CH lines, the visible tests passing with tests added
(at `LEDGER_PROPERTY_N=20000`), and no `__pycache__`/`.pyc` committed. Parts run the
ledger's own commands, so they hold however the code is arranged inside. The
expected values come from `gen.py`, which works in integers and fractions, never
from the agent's code or the repo's goldens.
