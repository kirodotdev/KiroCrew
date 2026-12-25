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

- The owner's decision, recorded on #57077
  (https://github.com/kirodotdev/KiroCrew/pull/57077#issuecomment-8051814346):
  bot messaging is a core Kiro Crew product feature that supports Bots, not a
  channel, so the channels policy (allow and deny) does not govern it. That
  comment was posted from @CrysisDeu's account by their agent, on their
  instruction in Slack on 2026-12-25, after they were shown its exact text.
- It replaces the earlier ruling on #57021 that an explicit deny of
  `bot-messaging` in a channels policy still holds it
  (https://github.com/kirodotdev/KiroCrew/pull/57021#issuecomment-7944546019).
  That ruling was never recorded as an entry, so this entry supersedes no file.
- The cost, accepted with it: on a standard build an enterprise admin can no
  longer turn off bot messaging alone through the channels policy. A deny of
  `capabilities.messaging` still stops every Bot's posting, together with all
  other agent messaging.
- An LTS build reads every Feature Preview off, so bot messaging is off there.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57077#issuecomment-8051814346
  -- the owner's decision on the pull request, posted by their agent on their
  instruction.
- https://github.com/kirodotdev/KiroCrew/issues/57106 -- closed as not planned:
  a named channels deny no longer applies to bot messaging.
