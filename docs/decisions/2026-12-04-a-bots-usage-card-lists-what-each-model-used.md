# A Bot's Usage card lists what each model used

Summary: A Bot's Usage card lists **By model** what each model the period's counted rows name used, its credits and its dollar cost (both when both are set), a blank model as **Model not reported**, credit models first by credits, then dollar-only ones by cost, every model listed and none while the figures read "At least".
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04

## Decision

A Bot's Usage card shows, under its figures, a **By model** list: one row per
model the period's counted rows name, with that model's credits (with the unit)
and its dollar cost, both when both are set; a blank model reads **Model not
reported**, credit models come first by credits, then dollar-only models by
cost, every model is listed, and the list is left out while the figures read
"At least".

## Why

- Every usage row the card already counts records its model, so this adds no
  recording, no setting and no route; a model switch moves the bill more than
  volume does.
- A worker the count dropped could have used a model the list would miss, so
  the list is not shown beside "At least" figures.
- Credits and dollars are never compared or converted, so a model billed in
  dollars is ordered after the credit models and neither unit reads as zero.
- Channel threads, sub-agent turns, removed jobs' runs, workers started by
  scheduled runs, cost estimates, runtime and active time, turn counts, counts
  of wakes, loop cycles and tool calls, grouping by session or harness, running
  sessions, the trend chart, per-item links, live updates beyond a refetch and a
  cross-Bot view stay open as follow-ups.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43484#issuecomment-7409638190 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43484 -- the issue.
