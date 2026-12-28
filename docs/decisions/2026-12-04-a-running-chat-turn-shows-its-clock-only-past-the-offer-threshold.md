# A running chat turn shows its clock only once it passes the offer threshold

Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-04
Supersedes: 2026-11-30-a-running-chat-turn-shows-how-long-it-has-run-and-offers-the-turn-done-toast.md

## Decision

The "Running for {elapsed}" chip above the composer shows nothing until the
turn has run past one minute (or the turn-done toast's longer minimum-turn-length
setting), whether that toast is on or off; from then on it shows the clock and,
while the toast is off, the one-click offer and "Don't offer again" as before.

## Why

- On a short turn the clock only repeats what the stop button already says; it
  is worth showing once a turn runs long.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47419 -- the maintainer's decision, in their own words.
- https://github.com/kirodotdev/KiroCrew/issues/43204 -- the issue the clock was built for.
