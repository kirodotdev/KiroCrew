# A failed follow-up is retried as a follow-up of its conversation

Summary: Retry on a failed sub-agent follow-up sends its task again as a follow-up of the conversation it ran in, with the failed run's settings, where a follow-up of that conversation starts; a run that is not a follow-up retries as a fresh run.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

Retry on a failed sub-agent run that was a follow-up of a conversation sends its task again
as a follow-up of the conversation it ran in, with the failed run's own settings, in the
directory a follow-up of that conversation starts in; a run that is not a follow-up retries
as a fresh run, as before.

## Why

- A follow-up's task was written for its conversation, and a retry is meant to run the same
  work again; a fresh run without that conversation is a different run.
- As a follow-up, a run that worked in its conversation's own run directory passes the
  spawn check through the conversation's key, as any follow-up does, so nothing new is
  admitted; as a fresh run it was refused.
- This also changes a follow-up that worked in a project folder: it used to retry as a fresh
  run without its conversation. A follow-up retried this way can be refused where a fresh run
  was not: while another run is on the conversation (two follow-ups of one conversation
  retried together, or a retry after the parent continued the conversation again), when the
  conversation is gone, or when what ended the follow-up came from the conversation itself.
- A follow-up of a follow-up continues the conversation it ran under, so it follows how
  continuing a conversation by a follow-up's own id is settled.

## Evidence

- The maintainer decision on issue 46425:
  https://github.com/kirodotdev/KiroCrew/issues/46425#issuecomment-7545669240
- https://github.com/kirodotdev/KiroCrew/issues/46425 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/46314 -- the follow-up's own run directory is
  admitted by its conversation's key.
