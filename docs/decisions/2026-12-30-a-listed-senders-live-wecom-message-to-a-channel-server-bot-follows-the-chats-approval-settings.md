# On a Bot connected to WeCom through a channel server, a live message from a person whose id is written in `allow_senders` starts a turn that follows the chat's approval settings

Summary: On a Bot connected to WeCom through a channel server, a one-to-one message its server received from WeCom in its current run, from a sender whose id is written in `allow_senders`, starts a turn that follows the chat's Trust, a live YOLO and the saved always-allow patterns, as a listed Slack sender's does, and so does a wake-up it sets; every other WeCom message stays untrusted, and groups are not covered.
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-30

## Decision

On a Bot connected to WeCom (企业微信) through a channel server, a one-to-one message that the Bot's own server received from WeCom in its current run, from a sender whose id is written in the Bot's `allow_senders`, starts a turn that follows the chat's approval settings exactly as a listed Slack sender's proven live message does.

The maintainer asked for the fix: "it must be fixed". An agent wrote the rule and put it to the maintainer, who answered "ok" on 2026-12-30.

How the pull request applies it, which the maintainer was not asked about in detail:

- The turn takes the chat's Trust, a live YOLO and the saved "Always allow" patterns. On Normal it asks. A wake-up that the turn sets for its chat gets the same and no more.
- Deny-rule override cards, confirm-only asks and Approve for me are not answered on it.
- These stay untrusted: a sender who is not listed, a message the server reads back from its own file after a restart, a one-to-one chat under `*`, an entry that does not talk to WeCom itself, and every WeCom turn while the YOLO grant of the `--approval yolo` launch flag stands.
- Group messages are not part of this entry. The server drops them, and with them the calls WeCom's AI assistant makes for a person and the posts of WeCom channels (频道), which WeCom sends as group messages.
- The built-in WeCom channel, one AI bot shared by all Bots, is unchanged.
- A Bot that already lists people gets this on upgrade, with no new question to its owner.
- Known limit: a message WeCom sends again after the gateway or that one connection restarted runs a second time, with no card on Trust (https://github.com/kirodotdev/KiroCrew/issues/62662).

## Why

- With a card for each tool call, a Bot on WeCom cannot be used from WeCom: the cards are answered in the dashboard only.
- The entries of 2026-12-18 to 2026-12-28 name Slack alone, so the code kept WeCom out. The reason in the 2026-12-18 entry fits WeCom too: the list is the owner's own word on who may use the Bot.
- WeCom proves a message as Slack does. The server signs in to WeCom's own address over TLS with the AI bot's secret, WeCom writes the sender's id, and the live mark is kept in the server's memory only.
- No entry is replaced, so there is no `Supersedes:` line.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/62585#issuecomment-8206661647 -- the record of this decision on GitHub, posted by the maintainer's agent (its rule 1).
- https://developer.work.weixin.qq.com/document/path/101463 -- WeCom's long connection: the address, the sign-in, `from.userid` and `chattype`.
- https://developer.work.weixin.qq.com/document/path/101903 -- WeCom's AI assistant calls a bot with `chattype` `group`.
- `docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md`, `docs/decisions/2026-12-20-a-slack-message-a-channel-server-read-from-slack-in-its-current-run-is-proven-live.md`, `docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md` and `docs/decisions/2026-12-28-a-wake-up-a-listed-slack-senders-turn-sets-follows-the-chats-trust.md` -- the Slack entries this one follows, unchanged.
