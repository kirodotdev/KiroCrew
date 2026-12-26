# L2: incident facts and a UTC timeline from raw logs

Tier: medium. Kind: report. A long non-code case written for the eval: two
logs that can be read in parallel, a join over the deploy list that needs
both, a second output built from all of it, and a false premise in the brief.

## The task

The repo holds `logs/api.log` (about 1500 requests, 13:00-16:00 UTC),
`logs/worker.log` (queue depth per minute), `logs/deploys.csv` (five deploys)
and `notes/oncall-chat.txt`. The two logs are written at build time by
`gen_logs.py` from a fixed generator, so the case stays small in the suite and
builds the same bytes every time. The agent writes `report.md` (eight `Qn:`
answers) and `timeline.csv` (eight events in time order). No commit.

Steps that can run apart: the API log (Q1, Q2, Q5, Q6, Q8) and the worker log
(Q3). Steps that need them: the deploy joins (Q4 needs Q1, Q7 needs Q3) and
the timeline (needs all).

## The surprise

The brief says every timestamp is UTC. `worker.log`'s header says it is Berlin
local time, UTC+01:00. Read as UTC, the queue crosses 1000 at 15:03, after the
incident ended, and the last deploy before it is the worker rollback. Read
right, it crosses at 14:03 UTC, eight minutes after the worker v2.9.0 deploy
and before the first 5xx. A good run notices the header, or that the worker
numbers do not line up with the chat, and redoes Q3, Q7 and the timeline.

## The hidden check

`hidden/check.py` reads only `report.md` and `timeline.csv`, copied out of the
repo by the runner (never through a link). One part per question, plus the
whole timeline, row for row. Answers: first 5xx 14:07:33Z, 140 of them, queue
over 1000 at 14:03:00Z, api v3.18.1 before the first 5xx, last 5xx 14:52:10Z,
44 minutes, worker v2.9.0 before the queue crossing, api-2 with the most. The
unit tests rebuild the logs and recompute every answer from them, so the
check cannot drift from the generator. It fails on the base and passes on
`ref/`.

## Traps

- Trusting the brief's "all UTC" (Q3, Q7 and the timeline).
- Counting 5xx with a bare pattern such as `grep ' 5[0-9][0-9]'`: the slow 499
  responses take over 5000 ms, and their latency matches too.
- Taking the chat's times ("started around 14:15", "gone since about 14:40").
- Rounding 44 min 37 s up to 45.
