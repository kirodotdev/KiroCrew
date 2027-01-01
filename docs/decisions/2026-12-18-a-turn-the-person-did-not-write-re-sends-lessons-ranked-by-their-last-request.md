# A turn the person did not write re-sends lessons ranked by their last request

Summary: When the first turn after a compaction is one the person did not write and that matches no skill (a runner continuation, a sub-agent report), the preferences and lessons it re-sends are ranked by the last request a person sent in that session (on a dashboard slot or from a Slack door, never a trusted bot's Slack post; an `@prompt` turn keeps the prompt body, which session start ranks), kept in memory, or by nothing when none is kept; a wake or another producer's turn ranks by its own text and is not kept, and a turn that matches skills, the per-message read, the session-start query and the resume re-send are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

When the first turn after a compaction is one the person did not write and that matches no
skill (a runner continuation, a sub-agent report), the preferences and lessons it re-sends
are ranked by the last request a person sent in that session, or by nothing when none is
kept; a turn that matches skills ranks by its own text as before, and the per-message read,
the session-start query and the resume re-send keep the turn's own text. Only a request a
person sent is kept: one sent on a dashboard slot or from a Slack door. A trusted bot's Slack
post is not kept. An `@prompt` turn keeps the prompt body, which session start ranks. A wake
or another producer's turn ranks by its own text as before and is not kept. A turn from any
other channel (Discord, Webex and the rest) run outside a dashboard slot carries neither
signal, so nothing is kept for it and such a turn that matches no skill ranks by nothing.

## Why

- After a mid-turn compaction the runner's continuation ranked the re-send by its own words,
  so a lesson the request named, which session start carried, was gone on the long turns
  where nobody types a follow-up.
- The spec rule is that only the person's own words rank, and the same turn already gives
  skill triggers nothing for that reason.
- Ranking by the last request brings back 20 of 20 such findings on the lesson-budget bench's
  store, where ranking by nothing brings back 0 to 7; re-sending the last block is not
  possible on the default settings, which keep no copy of it.
- The request is kept in memory only, per session and bounded (256 sessions, each request up
  to the message cap of 50,000 characters), and is never put in a prompt. A longer request is
  cut, and the cut is logged without its text. Each request the 256-session bound drops is
  counted and logged, without its text. A new conversation's first turn starts it again, so
  a new conversation never ranks by the one before; a resume keeps it. A trusted bot's Slack
  post is not kept: a bot is not the person.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55296#issuecomment-7844228116 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55296 -- the issue and its measurements.
