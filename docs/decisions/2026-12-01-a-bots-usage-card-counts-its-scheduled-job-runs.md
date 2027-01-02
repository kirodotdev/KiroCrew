# A Bot's Usage card counts its scheduled job runs

Summary: A Bot's Usage card also counts the runs of its current scheduled jobs and the replies typed in their chats, over the same periods and with the same "Not reported" rule; it reads "At least" when the schedules cannot be read, and a removed job's runs and the workers a scheduled run starts are not counted.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

A Bot's Usage card also counts the runs of the Bot's current scheduled jobs,
and the replies typed in their chats, from the same usage rows, over the same
periods, with the same "Not reported" rule; the card reads "At least" when the
schedules cannot be read, and the runs of a removed job (a one-time job removes
itself after a run that succeeds) and the workers a scheduled run starts are
not counted.

## Why

- A Bot's schedules already record that Bot, and their runs already record
  usage, so this adds no new recording.
- Channel threads, sub-agent turns, cost estimates, runtime, counts of wakes,
  loop cycles and tool calls, grouping by session, model or harness, running
  sessions, the trend chart, per-item links, live updates and a cross-Bot view
  stay open as follow-ups.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43484#issuecomment-7325401298 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43484 -- the issue.
