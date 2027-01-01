# A Bot's Goals tab shows its usage over a period, measured figures only

Summary: A Bot's Goals tab has a Usage section after Credits used for today, 7 days or 30 days, over its chat (heartbeat and check-ins included) and the worker sessions doing its tasks: credits or the reported dollar cost, model calls and input and output tokens; an unmeasured figure reads "Not reported", never 0, and a count that may miss worker sessions reads "At least".
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

A Bot's Goals tab has a Usage section right after Credits used, for today, 7
days or 30 days, across the Bot's chat (its heartbeat and check-ins included)
and the worker sessions it hands tasks to: credits, or the reported dollar
cost on a dollar-billed harness, plus model calls and input and output tokens
where the harness reports them; a figure nothing measured reads "Not
reported", never 0, and a count that may be missing some worker sessions reads
"At least".

## Why

- The owner needs to see which Bot is using the model, at the unit they
  configure and control, the Bot.
- Every figure comes from rows that are already recorded, so this first step
  adds no new recording and invents no number.
- Scheduled job runs, channel threads, sub-agent turns, cost estimates,
  runtime, counts of wakes, loop cycles and tool calls, grouping by session,
  model or harness, running sessions, a trend chart, per-item links, live
  updates and a cross-Bot view stay open as follow-ups.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43484#issuecomment-7297683861 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43484 -- the issue.
