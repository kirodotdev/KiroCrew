# Automatic consolidation can wait for a message from you, as an opt-in setting

Summary: `memory.defer_unattended_consolidation` (off by default) lets an automatic consolidation pass over turns with no message from a person wait for one, running anyway at 120 waiting rows or once the oldest is 24 hours old; a manual consolidate and messaging-channel sessions never wait.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

`memory.defer_unattended_consolidation`, a boolean that is off by default, lets
an automatic consolidation pass over turns with no message from a person wait
for a later pass that includes one, and run anyway once 120 rows are waiting or
the oldest waiting row is 24 hours old; a manual consolidate and
messaging-channel sessions are never deferred, and nothing waits while
`memory.fact_origin_gate` or `memory.lesson_origin_gate` is `enforce`.

## Why

- A tab that only automation drives (auto-nudges, cron notes, another session's
  messages) got, and billed, a consolidation pass after every wake.
- Off by default: nothing changes for anyone who does not turn it on, and rows
  written before the person-sent marker existed read as automated.
- It reads the same person-sent marker as `memory.fact_origin_gate`; there is no
  shadow mode and no counter.
- An origin gate at `enforce` judges a span by whether it holds a message from a
  person, so turns that waited for one would reach the gate beside it and keep
  what the gate drops today; with either gate enforcing, nothing waits.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43340#issuecomment-7297569205 --
  the maintainer's decision and the rules of the change.
- https://github.com/kirodotdev/KiroCrew/issues/43340 -- the issue.
