# Kiro bot messaging is a built-in feature, not a channel the channels policy governs

Summary: Superseded by the 2026-12-28 bot messaging preview entry. Kiro bot messaging is a built-in feature, not a channel: no `channels` rule holds its start, events or posting; only its `bot_messaging` Feature Preview (on by default) turns it on or off, each Bot's posting still asks `capabilities.messaging`, and a `channels` policy that would have held it, or has an entry matching `bot-messaging`, logs a warning at start.
Decided by: Zezhen Xu (owner, @CrysisDeu)
Date: 2026-12-26

## Decision

Kiro bot messaging is a core feature that supports Bots: no `channels` rule
(allow, deny or deny-all, enterprise or local) holds its start, events or
posting; only its `bot_messaging` Feature Preview, on by default, turns it on
or off, each Bot's posting still asks `capabilities.messaging`, and a
`channels` policy that would have held it, or has an entry matching
`bot-messaging`, only logs a warning at start.

## Why

- Zezhen's decision on #57077 (linked under Evidence), posted by an agent on
  Zezhen's instruction after Zezhen approved its text: bot messaging is a core
  Kiro Crew product feature that supports Bots, not a channel, so the channels
  policy (allow and deny) does not govern it.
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

- https://github.com/kirodotdev/KiroCrew/pull/57077#issuecomment-8089041626
  -- Zezhen's decision on the pull request, posted by an agent on Zezhen's
  instruction after Zezhen approved its text.
- https://github.com/kirodotdev/KiroCrew/pull/57077#issuecomment-8073055879
  -- Bolin's maintainer sign-off on the design: bot messaging stays on by
  default and is governed by its own `bot_messaging` setting, not by the
  channels policy.
- https://github.com/kirodotdev/KiroCrew/issues/57106 -- closed as not planned:
  a named channels deny no longer applies to bot messaging.
