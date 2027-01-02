# A bot's chat draws one line when memories are sent to it

Summary: A bot's chat also draws the one line a `memory.send` copy writes into it, like the pinned-memory line, with nothing to press; every other rule of the 2026-10-17 crewmate-chat entry and its 2026-11-03 and 2026-11-24 amendments stands (supersedes, in part, the 2026-10-17 entry's "draws no tool row at all" for that one row).
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-07
Supersedes: 2026-10-17-crewmate-chat-hands-off-to-worker-sessions.md (in part, for the `card` row with surface `received` only: "the chat draws no tool row at all" no longer holds for that one row; every other rule of that entry stands)

## Decision

A bot's chat also draws the line a `memory.send` copy writes into it, the way the pinned-memory line is drawn: one line, nothing to press. The line counts only the memories that send added to this bot. A send that added none draws no line, and an Undo that takes back every copy hides it. This narrows the 2026-10-17 entry's "the chat draws no tool row at all" for this one row; everything else in it, and in the 2026-11-03 and 2026-11-24 entries that amend it, stands.

## Why

- The maintainer ruled that the "memories received" notice is shown in the receiving bot's chat as one line, the way the pinned-memory line is shown.
- This entry narrows the 2026-10-17 entry by exactly one row kind: the `card` row with surface `received`. The chat still has no `spawn_run` or `spawn_sub_agents` and draws no launch card. Runtime `notice` rows and injected envelopes stay hidden, and the chat still draws no engine sub-agent card, as `2026-11-24-conductors-hand-work-to-sessions-and-engine-sub-agents-replace-spawn-run.md` rules.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/48458#issuecomment-7476818129 -- the maintainer's comment restating this decision.
- https://github.com/kirodotdev/KiroCrew/pull/48458#issuecomment-7476576422 -- the maintainer's first comment, replaced by the one above because it named the 2026-10-16 entry, which 2026-10-17 had already superseded.
- https://github.com/kirodotdev/KiroCrew/pull/47132 -- the change that applies it.
