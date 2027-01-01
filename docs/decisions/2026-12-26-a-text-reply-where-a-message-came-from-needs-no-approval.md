# A Bot's text reply into the conversation someone it listens to messaged it from needs no approval

Summary: When someone a Bot listens to messages it, the Bot's text reply (`send_message`, `reply_in_thread`) into that same conversation needs no approval in any chat mode: a plain message its own channel server received on a page that server vouched for, live or read back after a restart, from a sender its list admits (`*` only in a conversation the Bot lists, never a one-to-one direct message). Everything else keeps its current rule.
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-26

## Decision

The maintainer's text, unchanged:

> Maintainer decision: a Bot is like a person. When someone the Bot listens to messages it, a text reply into that same conversation needs no approval. Everything else keeps its current rule. I accept that the person sees the answer before the owner does.

The comment that carries it was posted by Zezhen's Bot, an agent, on Zezhen's instruction, after Zezhen approved the text in Slack; the comment says so. Zezhen did not type it on GitHub.

## Why

- The maintainer's reason, from the text above: a Bot is like a person, so an answer to someone it listens to does not wait for the owner's yes, and the maintainer accepts that the person sees the answer first.
- Its exact scope, as pull request #59835 implements it:
  - Only a text reply (the channel server's `send_message` or `reply_in_thread`) through the Bot's own channel facade, into the conversation the message came from.
  - The message is a plain message the Bot's own channel server received, on a page that server vouched for, live or read back after a restart.
  - Its sender is one the Bot's sender list admits: an id written in `allow_senders`, or anyone under `*` in a conversation the Bot lists. `*` never admits a one-to-one direct message (2026-12-21), so a reply there to a sender only `*` covers keeps its current rule.
  - A turn answers one conversation at most: queued messages from different conversations never share a turn.
- "Everything else keeps its current rule": a reaction, a button press, a file, an edit, a read, another server's tool and a message in any other conversation keep their current rule. Deny rules, governance, the operator's `confirm_tools` and a Bot's held limits still refuse or ask first. The reply still fires the PreToolUse hooks, is audited, and is scrubbed on the way out.
- This changes no earlier entry, so it has no `Supersedes:` line. The entries on YOLO and "Trust all tools" (2026-12-08, 2026-12-12, 2026-12-13) and on a listed sender's Slack message (2026-12-18, 2026-12-20, 2026-12-21) stay as written; this one adds a reply that asks nobody in every chat mode.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59835#issuecomment-8087082873 -- the maintainer's decision, posted on the pull request that makes the change (by Zezhen's Bot, on Zezhen's instruction, as the comment says).
- https://github.com/kirodotdev/KiroCrew/pull/59835 -- the pull request that implements it.
- https://github.com/kirodotdev/KiroCrew/issues/51563 -- the channel servers work it belongs to.
