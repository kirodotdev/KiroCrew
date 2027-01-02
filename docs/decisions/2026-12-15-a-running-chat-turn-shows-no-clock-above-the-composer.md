# A running chat turn shows no clock above the composer

Summary: The "Running for {elapsed}" chip above the composer is removed, with its "Notify me when done" offer; the turn-done toast is turned on from Settings > Notifications (supersedes the 2026-12-04 running-turn clock entry).
Decided by: @buluoray (maintainer)
Date: 2026-12-15
Supersedes: 2026-12-04-a-running-chat-turn-shows-its-clock-only-past-the-offer-threshold.md

## Decision

The "Running for {elapsed}" chip above the composer is removed, and with it
the chip's one-click "Notify me when done" offer and its "Don't offer again";
the turn-done toast is turned on from Settings > Notifications.

## Why

- The maintainer asked for the label to be removed.
- The stop button already shows that a turn is running.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/53908 -- the maintainer's decision, restated in a comment on the pull request that removes the chip.
