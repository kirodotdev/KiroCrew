# On a Bot connected to Slack through a channel server, an id written in `allow_senders` follows the chat's approval settings whoever posts under it, another Bot included, and `*` is every person in the Bot's listed channels

Summary: On a Bot connected to Slack through a channel server, a live message from an id written in the Bot's `allow_senders` follows the chat's approval settings whoever posts under it, another Bot or an app's post included, and `*` there is every person in the conversations the Bot's `allow_conversations` lists: never a bot, never a one-to-one direct message, and saved from the Bots page only beside a channel; the owner label stays a person's own post; supersedes the 2026-12-18 entry in that part.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-21
Supersedes: 2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md (in part: who counts as a listed sender; `*` and an app's post)

## Decision

The maintainer's text, unchanged:

> Maintainer decision, 2026-12-21 (Joe Guo, @iamwhatever), for a Bot connected to Slack through a channel server.
>
> > come on, 只要在名单里的都请尊重，如果我们真的要区别处理，setting那里必须说明。现在这样是bug啊，跟我的期待完全不同，赶紧给我修复
>
> > "Who it listens to" 那里应该有个额外的功能，即设置"*"允许所有channel里的人来使用，这里我们用channel来做permission控制
>
> In English: everyone on the Bot's "Who it listens to" list (`allow_senders`) is respected. A live Slack message from an id written there, a person's or another Bot's, starts a turn that follows the Bot's Trust. `*` in that list means every person in the channels listed under "Which channels it listens in": the channel list is the permission, and those people follow the Bot's Trust too. `*` never includes a Bot, gives no trust in a one-to-one direct message, and is saved only beside at least one channel. The owner label stays a person's own post. A button press, a reaction, an event that is not a message and a message not proven live stay untrusted. Any difference in treatment is stated on the settings page. This replaces the line of the 2026-12-18 decision that kept a sender heard only through `*` and an app's post untrusted.

## Why

- The maintainer's reason, from the text above: everyone on the list is respected, and a difference in treatment must be stated in the settings. A Bot whose id the owner wrote in the list was heard, and each of its messages started an untrusted turn, which no setting said.
- For `*`: the owner uses the channel list as the permission, so a whole channel can use the Bot without each member's id being listed.
- The 2026-12-18 entry says "posted by a person whose id is written in the Bot's allow_senders" and keeps "a sender heard only through `*`" and "an app's post" untrusted. This entry replaces that part only. The id written in the list decides, so an app's post under a listed id follows the chat's approval settings too; it is never headed `owner`. A sender heard only through `*` follows them when a person posted the message in a conversation the Bot's `allow_conversations` lists that is no one-to-one direct message.
- Everything else in the 2026-12-18 entry stands as written: what such a turn takes (the chat's Trust, a live YOLO grant, the saved always-allow patterns), what is not answered on it (deny-rule override cards, confirm-only MCP asks, Approve-for-me), who saves a new "Always allow", and that a message not proven live, an MCP event wake and every Slack turn under the `--approval yolo` launch grant stay untrusted. The 2026-12-20 entry on what "proven live" covers is unchanged.
- What `*` never gives, as built: a grant to a bot or an app's post (Slackbot's own post included), in a one-to-one direct message, on a Bot whose conversation list is empty, or on an entry whose chat app has no direct-message rule.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56692#issuecomment-7924223284 -- the maintainer's decision, posted on the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/56692 -- the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/56671 -- the issue it answers.
- `docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md` -- the entry this one replaces in part.
- `docs/decisions/2026-12-20-a-slack-message-a-channel-server-read-from-slack-in-its-current-run-is-proven-live.md` -- what "proven live" covers, unchanged.
