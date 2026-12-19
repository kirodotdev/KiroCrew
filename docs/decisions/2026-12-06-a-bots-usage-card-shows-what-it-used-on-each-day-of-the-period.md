# A Bot's Usage card shows what it used on each day of the period

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-06

## Decision

A Bot's Usage card shows, under **By model**, one row per gateway-local date of
the period, from the period start's date (or the thread binding's, if later)
through today, oldest first: the date (the last one reads **Today**), a bar of
the period's unit, and the date's value as text, under **Credits by day** (credits
and dollars, each only when set) or, for a period with no credits, **Cost by
day** (only the cost, a quiet date reading $0.00); a muted line says the first
and last days count only part of a day; the list is shown only with two or more
dates, not while the figures read "At least" or with a zero bar figure.

## Why

- The card already sums these rows and every row records when it ran, so the
  per-date sums add no recording, no setting and no route; they show how a
  Bot's use changes from day to day, for example around a pause.
- Each date's pair is decided as the totals are, so a dollar-only date never
  reads as zero credits, and every value is text read in order, not a
  hover-only figure.
- Channel threads, sub-agent turns, removed jobs' runs, workers started by
  scheduled runs, cost estimates, runtime and active time, turn counts, counts
  of wakes, loop cycles and tool calls, grouping by session or harness, running
  sessions, per-item links, live updates beyond a refetch and a cross-Bot view
  stay open as follow-ups.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43484#issuecomment-7452358402 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43484 -- the issue.
