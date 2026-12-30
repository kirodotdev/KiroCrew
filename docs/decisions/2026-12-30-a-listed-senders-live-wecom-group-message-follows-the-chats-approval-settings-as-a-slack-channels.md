# On a Bot connected to WeCom through a channel server, a live message in a group the Bot lists, from a listed sender, follows the chat's approval settings as a listed Slack channel's does

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-30

## Decision

On a Bot connected to WeCom (企业微信) through a channel server, a group the Bot lists in `allow_conversations` (by its WeCom chat id) is heard as a listed Slack channel is: its messages go into the Bot's own chat, and a live one from a sender whose id is written in `allow_senders` starts a turn that follows the chat's approval settings, as in a listed Slack channel.

An agent asked the maintainer in a Slack direct message on 2026-12-30: "in a group, do messages from people on the list also follow the Bot's Trust, as in Slack channels?" The maintainer answered: "没错" ("exactly").

How the pull request applies it, which the maintainer was not asked about in detail:

- Every WeCom group message goes into the Bot's own chat, the same chat its one-to-one messages reach, naming who wrote it and which group. Nothing routes a reply: the Bot answers where it chooses with its WeCom tools.
- A group the Bot does not list is dropped in the server before anything in it is fetched or kept. A group delisted while a message waited starts nothing.
- A group message that WeCom's AI assistant or a WeCom channel (频道) sends, which carries `compat_info`, is dropped before anything is kept, even in a listed group under a listed id: no person typed it.
- `*` in `allow_senders` stands for everyone in a group the Bot lists, as it stands for everyone in a listed Slack channel, and follows the chat's Trust too. It never admits a one-to-one chat. WeCom sends no bot's post to a group, so no bot is heard under `*`.
- What such a turn takes and what stays untrusted is the 2026-12-30 one-to-one entry's, unchanged.

## Why

- The maintainer's answer above: listed people in a group follow the Bot's Trust, as in Slack channels.
- The 2026-12-30 one-to-one entry left groups out because the server dropped them. The owner then chose to take all channels' messages as events into the Bot's main session, so a group is heard as a Slack channel is.

## Evidence

- <link to the comment that records the maintainer's answer> -- the record of this decision on GitHub.
- `docs/decisions/2026-12-30-a-listed-senders-live-wecom-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md` and `docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md` -- the entries this one follows, unchanged.
