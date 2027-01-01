# A Bot's Usage card shows when it last used the model and, to its owner, since when it is paused

Summary: A Bot's Usage card shows **Last used**, the newest counted row's time for the period (not shown when none counts or while the figures read "At least"), and to the Bot's owner, while its own pause stands, **Paused since**, when the current pause record began; the card shows the two times side by side and claims neither that something ran after the pause nor that nothing did.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

A Bot's Usage card shows one more figure row, **Last used**: the time of the
newest usage row the card counts for the chosen period, as a date and time,
left out when the period counts no row and while the figures read "At least";
and to the Bot's owner only, while the Bot's own pause stands, one more row,
**Paused since**: when the current pause record began. The card shows the two
times side by side and claims neither that something ran after the pause nor
that nothing did.

## Why

- Both times are already recorded (the usage rows and the pause record), so
  this adds no recording, no setting and no route; the pause time reaches the
  card through the read the page already keeps to the owner.
- A worker the count dropped could be newer, so an unmarked Last used beside
  "At least" figures would mislead.
- Channel threads, sub-agent turns, removed jobs' runs, workers started by
  scheduled runs, cost estimates, runtime and active time, completed-turn
  counts, counts of wakes, loop cycles and tool calls, grouping by session,
  model or harness, running sessions, the trend chart, per-item links, live
  updates beyond a refetch and a cross-Bot view stay open as follow-ups.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43484#issuecomment-7365680957 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43484 -- the issue.
