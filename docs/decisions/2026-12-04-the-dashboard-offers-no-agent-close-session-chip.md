# The dashboard offers no agent close-session chip

Summary: No agent reply offers a "Close session" chip: the dashboard rules do not teach the `<!-- option-action:close=<label> -->` tag and the follow-up bar does not render one; a close tag an older reply carries renders as nothing.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-04

## Decision

No agent reply offers a "Close session" chip: the dashboard rules do not teach
the `<!-- option-action:close=<label> -->` tag and the follow-up bar does not
render one, while a close tag an older reply carries renders as nothing.

## Why

- The chip adds no ability: the sidebar ✕, the row menu and Cmd/Ctrl+W already
  close a chat.
- It is a red chip right above the send button, and it closes with no dialog
  and no undo, guarded only by a second click within 3 seconds.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47419 -- the maintainer's decision, in their own words.
- https://github.com/kirodotdev/KiroCrew/pull/37053 -- the RFC that proposed the chip.
- https://github.com/kirodotdev/KiroCrew/pull/6823 -- the change that built it.
