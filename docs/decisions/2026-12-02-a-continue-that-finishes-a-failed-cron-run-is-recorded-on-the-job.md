# A Continue that finishes a failed cron run is recorded on the job

Summary: A Continue pressed in a persistent single-agent cron job's own tab right after a run that ended without a result, with nothing typed in between, records that turn's answer on the job as the run's result and success; no history row is added and nothing is delivered.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision

When a persistent single-agent cron run ended without a result and the person
presses Continue in the job's own tab, with nothing typed in between, and that
turn lands with `end_turn`, the job record takes the answer as the run's result
and the run as a success (`last_status`, `last_result`, the failure streak);
no history row is added, nothing is delivered, and an auto-paused job, a typed
"please continue", a Continue after the job has run again, a sequence step, a
stateless or `new_chat_per_run` job and a script or command job are left as they
are.

## Why

- The job's recorded state, the repeated cron-health alert and the previous
  result the next run is given all read the job record, so recording the run
  there removes all three harms.
- A history row or a new history status is not needed for any of them, and a
  `success` row would misattribute the failed scheduled attempt.
- Counting any landed turn, or a Continue after a typed question, would record
  a question's answer as the run's result.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46146#issuecomment-7355540603 --
  the decision, option (D).
- https://github.com/kirodotdev/KiroCrew/issues/46146 -- the report.
