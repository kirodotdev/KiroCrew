# A message a Bot's Slack listening rules delivered may get a text reply where it came from, with no approval, a DM let in by "everyone" included

Summary: For a Bot read by its Slack listening rules (`listen`, with `channel_servers.slack_listen_rules` on), a message the rules delivered may get a text reply where it came from with no approval, also a one-to-one DM that `direct_messages: "everyone"` let in; every other action asks as before (supersedes, in part, the 2026-12-26 text-reply entry: which messages a reply needs no approval for, for such a Bot).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2027-01-01
Supersedes: 2026-12-26-a-text-reply-where-a-message-came-from-needs-no-approval.md (in part: for a Bot read by its Slack listening rules, which messages get the reply with no approval; for a Bot read by its sender list the entry stands)

## Decision

The maintainer's text, unchanged:

> 按新规则送到 Bot 的消息，Bot 可以直接在原处用文字回复，不用批准。私信选"所有人"时也一样。别的动作，照旧该批就批。

In English: a message the new rules deliver to the Bot may get a text reply from the Bot right where it came from, with no approval. The same holds when direct messages are set to "everyone". Any other action asks for approval as before.

## Why

- The new rules are the Slack listening rules of `docs/request-for-change/rfc-bot-owned-mcp-subscriptions.md` §5.2, stored under `listen`. Under them, what the Bot listens to is what the rules deliver.
- What changes: under the 2026-12-26 entry a one-to-one DM that only `*` let in kept asking for the reply. For a Bot read by the listening rules, a DM that `direct_messages: "everyone"` lets in gets the reply with no approval.
- Told to the maintainer with the text, and accepted with it: this changes the 2026-12-26 entry for DMs let in by "everyone", and a stranger's DM can get a direct reply that nobody checks first.
- "Any other action asks as before": only the text reply changes. What else the 2026-12-26 entry says about that reply stands.
- For a Bot read by its sender list (`allow_senders`), the 2026-12-26 entry stands as written.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63762#issuecomment-8283388605 -- the maintainer's decision, his approval of its text and what he was told with it. An agent posted it from the maintainer's account at his request, as it says itself; he did not type it there.
- https://github.com/kirodotdev/KiroCrew/pull/63758 -- the pull request that builds the listening rules and this reply.
- https://github.com/kirodotdev/KiroCrew/issues/63728 -- the listening rules work it belongs to.
- `docs/decisions/2026-12-26-a-text-reply-where-a-message-came-from-needs-no-approval.md` -- the entry it changes in part.
