# An approval card asks again when a script it read changed

Summary: On the readable approval card, when a script file the card read has changed, been removed or cannot be read at the Allow press, the command does not run and a new card shows the current content and why it asks again.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-27

## Decision

The readable approval card records what it read for each script file it shows. When the person presses Allow, the gateway reads those files again. If any of them changed, was removed or cannot be read, that press does not run the command, and a new card shows the current content and says why it is asking again. The design says what window remains between that second read and the command running.

- Which calls: only a call that already shows a card listing a script file.
- Which mode: whichever mode raised that card. A call that runs without a card gets no new one.
- How often: once for each press that finds a file different from what the card read.

## Why

- The owner's words, 2026-12-27: "if a script changes after the card read it, ask again."
- It replaces showing the old content with no second check.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60942#issuecomment-8142521547 -- the owner's ruling, on the pull request that adds this entry.
