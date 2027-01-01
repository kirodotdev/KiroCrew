# A Slack thread takes up to 200 bot posts in a row by default, and says so once when it stops

Summary: The default of `slack.trusted_bot_turn_limit` is 200, not 5: a thread takes up to 200 bot posts in a row (from bots heard only through `*`, or trusted bots on the built-in Slack) until a person writes there, and the first refused post tells people once, by a dashboard notification and one line in the thread; supersedes the 2026-12-23 entry in that part.
Decided by: Bolin Chen (maintainer, @bolichen97), at the Crew owner's request (Joe Guo, maintainer, @iamwhatever)
Date: 2026-12-26
Supersedes: 2026-12-23-star-in-a-slack-bots-sender-list-includes-other-bots-and-a-thread-takes-a-bounded-run-of-their-posts.md (in part: the default of `slack.trusted_bot_turn_limit`)

## Decision

The maintainer's text, unchanged:

> Maintainer decision on `9e84f86457` (Bolin): **accept the new default turn limit of 200** for bot-to-bot threads. This replaces the 12-23 decision of 5.

In English: the default of `slack.trusted_bot_turn_limit` is 200, not 5. The bound itself stays: a thread takes at most that many posts in a row from bots heard only through `*` (on the built-in Slack, from trusted bots) until a person writes there. The first post refused at the limit tells people once: a dashboard notification, and one line in the thread saying how to start the count again.

## Why

- The owner's request: "5 is too low; and when the limit is hit, at least let people know, so a user can reset the count to continue the task."
- The owner's reason: 5 dropped a normal multi-part exchange between two bots without telling anyone (17 posts lost in one channel), and the other bot kept asking whether they had arrived.
- The maintainer accepted 200 as the new default for bot-to-bot threads, replacing the 5 of the 2026-12-23 entry.
- Everything else in the 2026-12-23 entry stands: `*` includes other bots in the listed conversations, a Bot never hears its own posts, a bot listed by id is not counted, and a person's message starts the count again.
- The risk accepted: a thread can run up to 200 bot-started turns in a row, each under the Bot's Trust, before the bound stops them and people are told.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59519#issuecomment-8081613448 -- the maintainer's decision, posted on the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/59519#issuecomment-8077341204 -- the owner's request for 200.
- https://github.com/kirodotdev/KiroCrew/pull/59519 -- the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/59511 -- the issue it answers.
- `docs/decisions/2026-12-23-star-in-a-slack-bots-sender-list-includes-other-bots-and-a-thread-takes-a-bounded-run-of-their-posts.md` -- the entry this one replaces in part.
