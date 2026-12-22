# Kiro bot messaging is a built-in feature, not a channel the channels policy governs

Decided by: Zezhen Xu (owner, @CrysisDeu)
Date: 2026-12-22

## Decision

Kiro bot messaging is a core feature that supports Bots: no `channels` rule
(allow, deny or deny-all, enterprise or local) holds its start, events or
posting; only its `bot_messaging` Feature Preview, on by default, turns it on
or off, each Bot's posting still asks `capabilities.messaging`, and a
`channels` policy that would have held it, or has an entry matching
`bot-messaging`, only logs a warning at start.

## Why

- The owner's ruling on #57077: bot messaging is a core product feature that
  supports Bots, not a channel, so it is taken out of channels governance
  entirely.
- It replaces the earlier ruling on #57021 that an explicit deny of
  `bot-messaging` in a channels policy still holds it
  (https://github.com/kirodotdev/KiroCrew/pull/57021#issuecomment-7944546019).
  That ruling was never recorded as an entry, so this entry supersedes no file.
- An LTS build reads every Feature Preview off, so bot messaging is off there.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57077#issuecomment-OWNER_COMMENT_PLACEHOLDER
  -- the owner restates the decision on the pull request.
- https://github.com/kirodotdev/KiroCrew/issues/57106 -- closed as not planned:
  a named channels deny no longer applies to bot messaging.
