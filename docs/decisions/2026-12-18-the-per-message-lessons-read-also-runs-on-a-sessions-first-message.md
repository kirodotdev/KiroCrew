# The per-message lessons read also runs on a session's first message

Summary: With `memory.inject_lessons_per_turn` at `shadow` or `enforce`, the per-message lessons read also runs on a fresh session's first message, against the session-start block as sent: at most three lessons and 2,000 characters whose lines that block does not hold. A slim resume gets none; `off` and the taught-first rule order stay as they are.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

With `memory.inject_lessons_per_turn` at `shadow` or `enforce`, the per-message lessons read
runs on every message but a slim resume, a fresh session's first message included, against the
session-start block as it was sent: at most three lessons and 2,000 characters whose lines that
block does not hold; `off`, the default, and the taught-first order of the rule block stay as
they are.

## Why

- Once taught rules fill the rule budget, an inferred standing rule that a session's first
  message names reached that message by no path: the rule block lists every taught rule first,
  and the per-message read skipped first messages.
- Running the opt-in read on the first message gives it what the start block's budget left out
  without changing the rule block every install gets.
- Reserving part of the default rule block for inferred rules would change what every install
  gets; leaving it would keep the opt-in setting idle on the message where a one-message
  session most needs it.
- The shadow stage's `seen` then counts first messages, so its receipt policy version moves
  from 1 to 2 and its sample window starts again.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55270#issuecomment-7841040611 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55270 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/40085 -- the taught-first rule order, which
  stays as it is.
