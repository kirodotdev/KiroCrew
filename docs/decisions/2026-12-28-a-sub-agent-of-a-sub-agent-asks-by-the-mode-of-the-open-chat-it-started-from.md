# A sub-agent of a sub-agent asks by the mode of the open chat it started from

Summary: While a person's dashboard chat is open, a tool call of a sub-agent of a sub-agent follows the mode of the chat that its chain started from: under Normal, Trust reads and Approve for me it shows the card that a direct sub-agent of that chat shows, once per call as there, and Trust and YOLO of that chat bring no new card; scheduled jobs, channels and closed chats stay as they are (supersedes 2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md (in part: only its words "another sub-agent")

## Decision

While a person's dashboard chat is open, a tool call of a sub-agent of a sub-agent follows the mode of the chat that its chain started from: under Normal, Trust reads and Approve for me it shows the card that a direct sub-agent of that chat shows, once per call as there, and Trust and YOLO of that chat bring no new card; scheduled jobs, channels and closed chats stay as they are.

How the pull request applies it, which the owner was not asked about: the card shows in that chat, a Trust that expires answers only the calls made while it lasts, and an app's chat stays as it is. A run in a chain from a chat on Trust that goes on with a conversation another chat started also stays as it was and shows no new card: a card there is a separate question for the owner.

## Why

- The owner was asked: "in a chat on Normal, may a sub-agent whose parent session cannot be found also show a card before it writes a file or runs a command?" The owner's words, 2026-12-28: "同意" (agreed).
- The owner was then asked about sub-agents of sub-agents in chats on "Trust reads" and "Approve for me", which have the same gap: "fix them together with Normal, or only Normal?" The owner's words, 2026-12-28: "一起" (together).
- The owner was told afterwards that on "Approve for me" a sub-agent then asks for writes that the chat itself lets through, as its direct sub-agents do today.
- In a chat on Normal the first sub-agent asked for a command and its own sub-agent did not.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/61898#issuecomment-8173114388 -- the owner's two answers, with the questions they answer. An agent posted this record from the owner's account and says so in it; the owner did not write the comment. The quoted words reached this entry through that agent.
- `docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md` -- the rule that asks for this entry.
