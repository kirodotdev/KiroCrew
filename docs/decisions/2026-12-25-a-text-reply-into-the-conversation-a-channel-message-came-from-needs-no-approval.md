# A text reply into the conversation a channel message came from needs no approval

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-25

## Decision

DRAFT -- the maintainer's own text goes here, unchanged, once posted on the pull
request:

> (empty: Zezhen's comment)

In a turn a channel message started, a text reply (`send_message`,
`reply_in_thread`) into a conversation whose messages are in that turn runs with no
approval card, whatever the turn's trust. The host sets the mark, never the text or
the model, and it ends with the turn. A deny rule, governance, a held Bot limit, an
organisation's `ask` rule and an operator `confirm_tools` pattern still win. Files,
edits, reactions, reads, other servers' tools and a reply anywhere else keep the
rule they have.

## Why

- A Bot is like a person: anyone it listens to may chat with it, and an answer
  never waits for someone's yes. A chat must never hang because a reply waits for
  approval.
- An untrusted channel turn takes no grant today (`card_origin_turn`), so each of
  its replies waited on the dashboard. This adds one exception: a text reply where
  the turn's messages came from. It grants no Trust or YOLO to anyone, so the
  `yolo-and-trust-stay-unbound` rule and the 2026-12-08, 2026-12-12, 2026-12-13,
  2026-12-18, 2026-12-21 and 2026-12-23 entries stand as written.

## Evidence

- (the pull request comment that carries the maintainer's text)
- (the pull request that makes the change)
- https://github.com/kirodotdev/KiroCrew/issues/51563 -- the WeCom channel issue
  where the reply wait was found.
