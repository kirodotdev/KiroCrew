# The chat you have open stays in the session list under the In progress and Recent chips, as under Unread

Summary: With the In progress or Recent status chip on, the chat open in the main pane stays in the session list until another chat is opened, as under Unread; Pinned, Conductor mode, the search and the other filters are unchanged, with no setting.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

With the In progress or Recent status chip on, the chat open in the main pane
stays in the session list until another chat is opened, whether or not it
still matches the chip, as the Unread chip already keeps it; Pinned, Conductor
mode, the search and the other filters are unchanged, and there is no setting.

## Why

- Issue #36670 asks that the row you are working in not leave the list
  whenever the open chat stops matching a show-only chip, and names In
  progress when its turn finishes.
- #37210 kept the open chat listed under Unread only and left the rest open on
  the issue.
- The decision gives the reason: the open chat can stop matching Unread, In
  progress or Recent while you are still in it, and the row you are working in
  should not leave the list under your cursor.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/36670#issuecomment-7236239692 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/36670 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/37210 -- the Unread case.
