# On a Bot connected to Slack through a channel server, `*` in `allow_senders` includes other bots too, and a thread takes only a bounded run of posts from bots heard through `*`

Summary: On a Bot connected to Slack through a channel server, `*` in `allow_senders` includes other bots and apps in the listed conversations too, and their live messages follow the chat's approval settings as a person's do; a Bot never hears its own posts, and a thread takes at most `slack.trusted_bot_turn_limit` posts in a row from bots heard only through `*` until a person writes there; supersedes the 2026-12-21 entry in that part.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-23
Supersedes: 2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md (in part: whether `*` includes a bot)

## Decision

The maintainer's text, unchanged:

> Maintainer decision, 2026-12-23 (Joe Guo, @iamwhatever), for a Bot connected to Slack through a channel server.
>
> > 请修复，*也要包括bot，我们需要让bot互相聊
>
> In English: fix it. `*` in a Bot's "Who it listens to" list (`allow_senders`) includes bots too, because Bots need to talk to each other. A live Slack message from any other bot or app in a channel listed under "Which channels it listens in" is heard and starts a turn that follows the Bot's Trust, the same as a person's under `*`. A Bot never hears its own posts. So that two Bots on `*` cannot answer each other without end, a thread takes at most `slack.trusted_bot_turn_limit` posts in a row (5 by default) from bots heard only through `*`, until a person writes there; a bot whose id is written in the list is not counted. `*` still gives no trust in a one-to-one direct message and stands for nobody while the Bot lists no channel. The settings page states the limit. This replaces the line "`*` never includes a Bot" of the 2026-12-21 decision; the rest of that entry stands.

## Why

- The maintainer's reason, from the text above: Bots need to talk to each other. With `*` in both Bots' lists, each Bot's server dropped the other's posts, so each Bot's id had to be written by hand in the other's list.
- The 2026-12-21 entry says "`*` never includes a Bot" and lists "a grant to a bot or an app's post (Slackbot's own post included)" among what `*` never gives. This entry replaces those two statements only. A bot or an app's post in a conversation the Bot's `allow_conversations` lists is heard through `*` and follows the chat's approval settings as a person's does there.
- The earlier rule also kept two bots on `*` from answering each other without end. The bound replaces it: per Bot and thread (the top level of a conversation counts as one thread), the turns in a row started by bots whose id the list does not name stop at `slack.trusted_bot_turn_limit`, the limit the built-in Slack already uses for trusted bots, and a person's message there starts the count again. A bot the owner listed by id is not counted, as before.
- Everything else in the 2026-12-21 entry stands as written: a written id counts whoever posts under it, `*` gives no trust in a one-to-one direct message, on a Bot whose conversation list is empty, or on an entry whose chat app has no direct-message rule, `*` is saved only beside at least one channel, the owner label stays a person's own post, and a button press, a reaction, an event that is not a message and a message not proven live stay untrusted. The 2026-12-18 and 2026-12-20 entries are unchanged.
- The risk the maintainer accepts: with `*`, any bot or app that can post in a listed channel can start a turn that runs tools under the Bot's Trust, and what a bot says can come from someone else's input.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/58050#issuecomment-8012980646 -- the maintainer's decision, posted on the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/58050 -- the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/57999 -- the issue it answers.
- `docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md` -- the entry this one replaces in part.
