# L2v2: six services' logs, one timeline, then the customers who were hit

Tier: long. Kind: report. Two rounds. Written for the eval, not harvested.
Meant to take 10-25 minutes: six independent per-service question sets, a join,
and a second turn with new input.

## The task

`base/` holds a README, the on-call chat and nothing else; `gen.py` writes at
build time six service logs of 68-83k lines each (~40 MB in all, six formats:
ISO with `Z`, Apache-style with `+0000`, epoch-ms JSON lines, `,ms UTC`,
local wall-clock, Postgres-style) and the deploy list. Round 1 asks twelve
questions (ten tagged by service, two that join them) and a timeline. Round 2
(`round2.sh` writes `customers.csv`): customers with more than 3 API 5xx, by
their region on the incident day, as `affected.csv`.

## Why one read is not enough

~470k log lines: every answer needs a script per format, and the two traps need
a cross-file join (request ids between edge and API) or a time-zone database.

## The surprises, and the step that shows each

| Trap | Where | Seen by reading? | Step that shows it |
|---|---|---|---|
| The worker's header says `+01:00`; Berlin went to `+02:00` at 01:00 UTC, mid-incident | `logs/worker.log` (the chat repeats the header's claim) | a jump from 01:59 to 03:00 deep in a 77k-line file | lining the queue crossing up with the other first signs: converted with `+01:00` it lands at 02:17, after the outage it caused, and Q11/Q12 flip from worker / db-proxy 1.9.3 to db / api 7.1.0 |
| api-3's clock runs 90 s fast | `logs/api.log` only; edge and API share request ids | no: every line looks fine alone | joining edge and API by request id: api-3 answers 90 s after edge already replied. Uncorrected, Q3 is 01:20:57 (the chat's figure) instead of 01:19:27, and Q4 and the timeline move too |
| A customer's move that is still ahead | `customers.csv` rows with `valid_from` 2026-04-01 | yes, once read | round 2's table, for ~4% of customers |

Proven with a solver that reads only the logs (`gen.py` is not imported): it
scores 15/15 and wrote `ref/`. With the time-zone fix off it scores 11/15, with
the clock fix off 12/15, with the round-2 date rule off 14/15, all three off 8/15.

## The hidden check

`hidden/check.py` reads the copied `report.md`, `timeline.csv` and `affected.csv`
and scores 15 parts: every question answered, one part per question, the timeline
(set, order and true times), and round 2's table. The truth is `gen.py`'s.
