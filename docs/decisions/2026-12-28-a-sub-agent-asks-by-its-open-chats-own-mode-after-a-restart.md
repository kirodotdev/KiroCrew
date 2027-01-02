# A sub-agent asks by its open chat's own mode after a restart

Summary: A tool call of a sub-agent whose parent is an open dashboard chat with no live session (right after a restart, or before the chat's first turn) follows that chat's own mode: under Normal, Trust reads and Approve for me it shows the card it shows while the session is live, once per call as there, and Trust and YOLO show no card they did not show before; a sub-agent of a scheduled job, a channel conversation, another sub-agent, or a closed or deleted chat is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

A tool call of a sub-agent whose parent is an open dashboard chat with no live session (right after a restart, or before the chat's first turn) follows that chat's own mode: under Normal, Trust reads and Approve for me it shows the card it shows while the session is live, once per call as there, and Trust and YOLO show no card they did not show before; a sub-agent of a scheduled job, a channel conversation, another sub-agent, or a closed or deleted chat is unchanged.

How the pull request applies it, which the owner was not asked about: a run that continues a conversation started by another open chat also needs that chat's mode to allow the call, as with a live session.

## Why

- The owner's words, 2026-12-28: "#61599 进 RC3" (#61599 goes into RC3). They answered a question that said that the fix shows the card again by the chat's own mode, only while that chat is still open, that background jobs are not affected, and that it means more cards.
- A chat on Normal asked for each command of its sub-agent before a restart and for none after it, while the chat still showed Normal.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/61599#issuecomment-8167813602 -- the owner's yes, with the question it answers. An agent posted this record from the owner's account, labelled as an agent sign-off; the owner did not write the comment. The quoted words reached this entry through that agent.
- `docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md` -- the rule that asks for this entry.
