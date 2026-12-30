# On a Bot connected to WeCom through a channel server, a live message in a group the Bot lists, from a listed sender or from anyone there under `*`, follows the chat's approval settings as a listed Slack channel's does

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-30

## Decision

On a Bot connected to WeCom (企业微信) through a channel server, a group the Bot lists in `allow_conversations` (by its WeCom chat id) is heard as a listed Slack channel is: its messages go into the Bot's own chat, and a live one from a sender whose id is written in `allow_senders` starts a turn that follows the chat's approval settings, as in a listed Slack channel.

`*` in `allow_senders` stands for everyone in a group the Bot lists, as it stands for everyone in a listed Slack channel, and they follow the chat's Trust too. It never admits a one-to-one chat.

An agent asked the maintainer two questions in a Slack direct message on 2026-12-30.

First: "in a group, do messages from people on the list also follow the Bot's Trust, as in Slack channels?" The maintainer answered: "没错" ("exactly").

Second: "with `*` in the list, everyone in that group follows Trust and may have the Bot use tools without approval, as in Slack channels now; the same for WeCom groups?" The maintainer answered: "要一样，bot所有东西都是trust，bot之后会有单独的permission" ("it must be the same; everything about the Bot is Trust; the Bot will get its own permissions later").

How the pull request applies it, which the maintainer was not asked about in detail:

- Every WeCom group message goes into the Bot's own chat, the same chat its one-to-one messages reach, naming who wrote it and which group. Nothing routes a reply: the Bot answers where it chooses with its WeCom tools.
- A group the Bot does not list is dropped in the server before anything in it is fetched or kept. A group delisted while a message waited starts nothing.
- A group message that WeCom's AI assistant or a WeCom channel (频道) sends, which carries `compat_info`, is dropped before anything is kept, even in a listed group under a listed id: no person typed it.
- WeCom sends no bot's post to a group, so no bot is heard under `*`.
- What such a turn takes and what stays untrusted is the 2026-12-30 one-to-one entry's, unchanged.

## Why

- The maintainer's answers above: listed people in a group, and everyone there under `*`, follow the Bot's Trust, as in Slack channels. Separate permissions for a Bot come later.
- The 2026-12-30 one-to-one entry left groups out because the server dropped them. The owner then chose to take all channels' messages as events into the Bot's main session, so a group is heard as a Slack channel is.

## Evidence

- <link to the comment that records the maintainer's answers> -- the record of this decision on GitHub.
- `docs/decisions/2026-12-30-a-listed-senders-live-wecom-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md` and `docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md` -- the entries this one follows, unchanged.
