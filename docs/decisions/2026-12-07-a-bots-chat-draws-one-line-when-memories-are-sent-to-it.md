# A bot's chat draws one line when memories are sent to it

Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-07
Supersedes: 2026-10-16-crewmate-chat-draws-the-spawn-run-card.md

## Decision

A bot's chat also draws the line a `memory.send` copy writes into it, the way the pinned-memory line is drawn: one line, nothing to press. The line counts only the memories that send added to this bot. A send that added none draws no line, and an Undo that takes back every copy hides it. Every other rule of the 2026-10-16 entry, and of the 2026-10-09 entry it narrows, stands.

## Why

- The maintainer ruled that the "memories received" notice is shown in the receiving bot's chat as one line, the way the pinned-memory line is shown.
- This entry narrows the 2026-10-16 entry by exactly one row kind: the `card` row with surface `received`. No runtime `notice` row, no other tool row and no injected envelope is drawn.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/48458#issuecomment-7476576422 -- the maintainer's comment restating this decision.
- https://github.com/kirodotdev/KiroCrew/pull/47132 -- the change that applies it.
