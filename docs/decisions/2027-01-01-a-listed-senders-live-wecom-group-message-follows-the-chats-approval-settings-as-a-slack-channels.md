# On a Bot connected to WeCom through a channel server, a live message in a group the Bot lists, from a listed sender or from anyone there under `*`, follows the chat's approval settings as a listed Slack channel's does

Summary: On a Bot connected to WeCom through a channel server, a message in a WeCom group the Bot lists by chat id goes into the Bot's own chat, and a live one its server received in its current run, from a sender whose id is written in `allow_senders` or from anyone in that group when the list holds `*`, starts a turn that follows the chat's Trust, a live YOLO and the saved always-allow patterns, as a listed Slack channel's does, on Linux, macOS and Windows; a group not listed, and a message from WeCom's AI assistant or a WeCom channel, is dropped.
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2027-01-01

## Decision

On a Bot connected to WeCom (企业微信) through a channel server, a group the Bot lists is heard as a listed Slack channel is: its messages go into the Bot's own chat, and a live one from a sender whose id is written in `allow_senders`, or from anyone in that group when the list holds `*`, starts a turn that follows the chat's approval settings.

The maintainer's statement on the pull request, 2027-01-01:

> My decision for WeCom groups on a channel server Bot: in a group the Bot lists by chat id, a live message from a listed person follows the Bot chat's Trust, the same as in a listed Slack channel. If the list has *, this is true for everyone in that group. It holds on Linux, macOS and Windows, with the lighter check from #62667 on macOS and Windows. Messages from groups the Bot does not list, from WeCom's AI assistant and from WeCom channels are dropped.

Before that, in a Slack direct message on 2026-12-30, the maintainer answered the design questions. The Chinese is the exact wording; the English is a translation.

- Where a channel's messages go: "所有channel都走events进主session" (all channels go in as events to the main session). So a WeCom group gets no session of its own.
- Replies: "这个bot自己会决定" (the Bot decides that itself). The Bot decides whether and where to answer; nothing routes a reply.
- Asked: "群里，名单上的人发的消息，也跟随 Bot 的 Trust 吗（和 Slack 频道一样）？" (in a group, do messages from people on the list follow the Bot's Trust too, as in a Slack channel?). Answered: "没错" (exactly).
- Asked: "如果名单里写的是 `*`，就是这个群里所有人都跟随 Trust，都能让 Bot 用工具，不用批准。Slack 频道现在就是这样。WeCom 群也一样吗？" (with `*` in the list, everyone in that group follows Trust and can have the Bot use tools without approval; Slack channels work like that now; the same for WeCom groups?). Answered: "要一样，bot所有东西都是trust，bot之后会有单独的permission" (it must be the same; everything of a Bot is Trust, and Bots will get a separate permission later).

Chosen by the agent, not asked:

- Where a message from a group the Bot does not list is dropped: in the server, before anything in it is fetched or kept. A group delisted while a message waited starts nothing.
- `*` never admits a one-to-one chat. WeCom sends no bot's post to a group, so no bot is heard under `*`.
- How a message from WeCom's AI assistant or a WeCom channel (频道) is told apart: by the `compat_info` it carries. It is dropped before anything is kept, even in a listed group under a listed id.
- What such a turn takes and what stays untrusted is the 2026-12-30 one-to-one entry's, unchanged.

## Why

- The maintainer's statement above: listed people in a listed group, and everyone there under `*`, follow the Bot's Trust, as in Slack channels, on every system the proof runs on. Separate permissions for a Bot come later.
- The 2026-12-30 one-to-one entry left groups out because the server dropped them. With every channel's messages going to the Bot's main session, a group is heard as a Slack channel is.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/62909#pullrequestreview-6583669796 -- the maintainer's statement on this pull request.
- https://github.com/kirodotdev/KiroCrew/issues/62891#issuecomment-8221462620 -- the record of the Slack answers on GitHub.
- `docs/decisions/2026-12-30-a-listed-senders-live-wecom-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md`, `docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md` and `docs/decisions/2027-01-01-a-channel-servers-message-is-proven-live-on-macos-and-windows-too-under-a-lighter-bar-than-on-linux.md` -- the entries this one follows, unchanged.
