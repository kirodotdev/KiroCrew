# A command whose same-line variable substitutions add more than 20 KiB of text in one check is refused

Summary: The command check refuses a command whose same-line variable substitutions add more than 20 KiB of text in one check, with its own refusal no session override waives and a note to write the value out or split the command, whatever rules are on; under that amount every command keeps its answer.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

The command check refuses a command whose same-line variable substitutions add more
than 20 KiB of text in one check (summed over every reading and every nested text,
each distinct text counted once), with its own refusal that no session override
waives and a note to write the value out or split the command, whatever rules are on;
under that amount every command keeps its answer.

## Why

- The issue asks for this trade: a command the check allows is either allowed in
  bounded time or refused outright, never allowed unread. A long value used many
  times cost the check seconds to minutes of CPU on the gateway's event loop.
- The check already refuses past its own read budgets, and the 20 KiB amount is the
  size of the largest command it reads at all.
- Across 1,399 ordinary shell texts from the repository and its website
  dependencies, the largest addition for a command allowed then was about 6 KiB as
  typed; a command wrapped in `bash -c '...'` counts about three times as much.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/41559#issuecomment-7235699632 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/41559 -- the issue.
