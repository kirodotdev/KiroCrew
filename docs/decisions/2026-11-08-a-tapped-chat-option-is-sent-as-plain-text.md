# A tapped option in a chat channel is always sent to the agent as plain text

Summary: A tapped option in a chat channel is always sent to the agent as plain text: it never runs as a command and never loads a saved prompt or a skill, so no option is refused; typed messages are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-08

## Decision

A tapped option in a chat channel is always sent to the agent as plain text: it never runs as a command and never loads a saved prompt or a skill, so no option is refused and every card stays answerable with one tap; typed messages are unchanged.

## Why

- The maintainer, ruling on how a chat channel treats a tapped `[OPTIONS:]` button whose label looks like a command: "Channels have no composer to hold a refused label, and sending the text is what a tap means."

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/30028#issuecomment-6722171517 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/pull/31008 -- a merged part of the fix.
- https://github.com/kirodotdev/KiroCrew/pull/42606 -- a merged part of the fix, for a thread linked to a dashboard session.
