# Kiro bot messaging is a Feature Preview, off by default, and while it is on no `channels` rule and no `capabilities.messaging` rule holds it

Summary: Kiro bot messaging is a Feature Preview (`bot_messaging`), off until the person turns it on; while it is on, no `channels` rule and no `capabilities.messaging` rule holds its start, events or tools, and a policy that would have held it only logs a warning at start. Supersedes the 2026-12-26 entry.
Decided by: Zezhen Xu (owner, @CrysisDeu)
Date: 2026-12-28
Supersedes: 2026-12-26-bot-messaging-is-a-feature-not-a-channel.md

## Decision

Kiro bot messaging stays a Feature Preview (`bot_messaging`) that is off until
the person turns it on; while it is on, neither a `channels` rule nor
`capabilities.messaging` (enterprise or local) holds its start, events or tools,
and a policy that would have held it only logs a warning at start.

## Why

- The entry this replaces says the preview is on by default. Zezhen, on
  2026-12-28: "What I meant is the bot messaging should still be a feature
  preview while we test it", and once it is enabled "the governance shouldn't
  block this feature".
- That entry also kept `capabilities.messaging` on each Bot's posting. Zezhen,
  the same day: "exclude the bot messaging tools from it, it's the core of the
  new bot chat".
- The rest of that entry stands: bot messaging is a built-in feature that
  supports Bots, not a channel.
- The cost, accepted with it: an admin who forbids agent messages no longer
  stops Bots from posting in Kiro Crew's own channels. `capabilities.messaging`
  still holds every other agent message, a channel server that is only named
  `bot-messaging` included.
- An LTS build reads every Feature Preview off, so bot messaging is off there.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60999 -- the pull request that adds
  this entry, where Zezhen restates the decision in a comment.
- https://github.com/kirodotdev/KiroCrew/pull/57077 -- the pull request that
  turned the preview on by default and took it out of the `channels` policy.
