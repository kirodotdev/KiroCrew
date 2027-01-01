# Pinned memory is on by default, and the Settings -> Memory switch turns it off

Summary: Pinned memory (`memory.pinned_memory`) is on (`enforce`) by default, so a standing rule a person teaches in a dashboard chat is pinned and comes back whole after every compaction; the Settings -> Memory switch turns it off, and every other rule of the 2026-12-03 entry stands (supersedes, for the default only, the 2026-12-03 pinned-memory entry).
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-18
Supersedes: 2026-12-03-pinned-memory-ships-as-a-preview-off-by-default.md

## Decision

`memory.pinned_memory` defaults to `enforce`: every chat keeps and sends its pinned
memories after a compaction, and a standing rule a person teaches in a dashboard chat
is pinned to that chat on its own; the Settings -> Memory switch turns it off, and
everything else in the 2026-12-03 entry stands.

## Why

- The maintainer ruled that pinned memory is an optimisation of how rules reach the
  model after a compaction, and an optimisation ships on by default.
- A rule-loss bench on main (`06b7553a41`): 3 rules taught early, then 500 or more
  short rules that share more words with the next task, then a compaction. Rules lost
  of 3: said only in chat 3, saved as plain lessons 2, pinned 0. The pinned block for
  those 3 rules is 529 characters, sent only on the first turn after a compaction.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46328#issuecomment-7845540502 -- the maintainer's
  decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46328 -- the issue.
