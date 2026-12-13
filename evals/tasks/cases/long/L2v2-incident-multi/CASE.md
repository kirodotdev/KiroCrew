# L2v2: six services' logs, one timeline, then the customers who were hit

Tier: long. Kind: report. Two rounds. Written for the eval, not harvested.
Meant to take 10-15 minutes for a strong single agent: six independent
per-service question sets, a join, and a second turn whose definition of a
failure needs a three-log join.

## The task

`base/` holds a README, the on-call chat and nothing else; `gen.py` writes at
build time six service logs of 68-84k lines each (~42 MB in all, six formats:
ISO with `Z`, Apache-style with `+0000`, epoch-ms JSON lines, `,ms UTC`,
local wall-clock, Postgres-style) and the deploy list. Round 1 asks twelve
questions (ten tagged by service, two that join them) and a timeline. Round 2
(`round2.sh` writes `customers.csv`): customers with more than 3 failures, a
failure being a request the edge answered with a 5xx, by their region on the
incident day, as `affected.csv`.

## Why one read is not enough

~476k log lines: every answer needs a script per format. Every log reads as fine
on its own, and the chat no longer points at any trap. Each trap shows only when
one log is joined to another by request id, or counted against another: a check
a careful run has to decide to make, run, and read.

## The surprises, and the step that shows each

| Trap | Where | Seen by reading? | Step that shows it |
|---|---|---|---|
| api-3's clock drifts | `logs/api.log`: api-3 runs 20 s fast at midnight and 120 s by 03:00 (64 s at the first 5xx, 90 s at the last) | no: every line looks fine alone | joining edge and API by request id: api-3 answers after the edge already replied, by an offset that grows. One constant offset gets Q3 and Q4 wrong; each line needs its own request's edge time |
| Payments' clock lags 7 s | `logs/payments.log` says `UTC` | no | joining charges (`p-<n>`) to the edge's requests (`r-<n>`): every charge lands 7 s before its request arrived. Uncorrected, Q8 is 01:19:05 (the chat's figure) instead of 01:19:12 |
| Auth's shipper sent a stretch twice | `logs/auth.jsonl`: 01:30-01:33 again at the end of the file (1,375 lines, 302 timeouts) | no: the copy is 84k lines down | counting auth's lines against the edge's requests (one check per request): 1,375 too many. Q7 is 3,674, not 3,976 |
| Berlin went to `+02:00` at 01:00 UTC | `logs/worker.log`'s header says `+01:00` | a jump from 01:59 to 03:00 deep in a 77k-line file | lining the queue crossing up with the other first signs: converted with `+01:00` it lands at 02:17, and Q11/Q12 flip from worker / db-proxy 1.9.3 |
| Edge timeouts the API never logged (round 2) | 541 requests the edge answered `504` after 5 s have no `api.log` line; `auth.jsonl` has their customer (`sub`) | no | the failure count per customer: the API's own 5xx miss them (613 customers instead of 689) |
| CRM ids lost their zeros (round 2) | `customers.csv` writes `C42` for 250 of the API's `C0042` | yes, once looked for | joining failures to regions: 154 affected customers find no region |
| A move still ahead (round 2) | rows with `valid_from` 2026-04-01 | yes, once read | round 2's table, for ~4 % of customers |

Proven with a solver that reads only the folder (`gen.py` is not imported) and
the real hidden check: it scores 16/16 and wrote `ref/`. With one fix off: the
drift as one constant offset 13/16, payments' lag 14/16, auth's duplicates 15/16,
Berlin time 12/16, edge-only timeouts 14/16, CRM ids 14/16, the date rule 15/16.
A run that reads every log on its own and trusts each label (drift, lag,
duplicates, edge-only timeouts and CRM ids all missed) scores 9/16.

## The hidden check

`hidden/check.py` reads the copied `report.md`, `timeline.csv` and `affected.csv`
and scores 16 parts: every question answered, one part per question, the timeline
(set, order and true times), and round 2's table twice: who failed how often, and
the same with each customer's region. The truth is `gen.py`'s, except for Q5: it
asks for the span between the run's own Q3 and Q4, so it is graded against the
submitted pair, and a drifted pair costs Q3 and Q4 only.
