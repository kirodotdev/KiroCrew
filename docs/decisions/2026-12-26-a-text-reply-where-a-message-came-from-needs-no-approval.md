# A Bot's text reply into the conversation someone it listens to messaged it from needs no approval

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-26

## Decision

The maintainer's text, unchanged:

> Maintainer decision: a Bot is like a person. When someone the Bot listens to messages it, a text reply into that same conversation needs no approval. Everything else keeps its current rule. I accept that the person sees the answer before the owner does.

The comment that carries it was posted by Zezhen's Bot, an agent, on Zezhen's instruction, after Zezhen approved the text in Slack; the comment says so. Zezhen did not type it on GitHub.

## Why

- The maintainer's reason, from the text above: a Bot is like a person, so an answer to someone it listens to does not wait for the owner's yes, and the maintainer accepts that the person sees the answer first.
- How pull request #59835 reads "someone the Bot listens to messages it" and "a text reply into that same conversation":
  - The message is a plain message the Bot's own channel server received from a sender the Bot's sender list admits, live or read back after a restart.
  - A reaction, a button press, a file, an edit and a message in any other conversation are not covered and keep their current rule.
  - A turn answers one conversation at most: queued messages from different conversations never share a turn.
  - The reply is the server's text tool (`send_message`, `reply_in_thread`) through the Bot's own facade, into that conversation.
- "Everything else keeps its current rule": deny rules, governance, the operator's `confirm_tools` and a Bot's held limits still refuse or ask first. The reply still fires the PreToolUse hooks, is audited, and is scrubbed on the way out.
- This changes no earlier entry, so it has no `Supersedes:` line. The entries on YOLO and "Trust all tools" (2026-12-08, 2026-12-12, 2026-12-13) and on a listed sender's live Slack message (2026-12-18, 2026-12-20) stay as written; this one adds a reply that asks nobody in every chat mode.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59835#issuecomment-8087082873 -- the maintainer's decision, posted on the pull request that makes the change (by Zezhen's Bot, on Zezhen's instruction, as the comment says).
- https://github.com/kirodotdev/KiroCrew/pull/59835 -- the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/51563 -- the channel servers work it belongs to.
