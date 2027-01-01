# While a slow result is pending, the agent does the ready work of the request and starts independent slow work together

Summary: By default, for every user and without a setting, the agent does the parts of a request that are already possible while a job, CI, a review, an approval, a deploy or a sub-agent is pending, starts independent slow work together, and ends its turn only when nothing is left to do without the result; it never passes a gate early.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29

## Decision

By default, for every user and without a setting, the agent does the parts of a
request that are already possible while a job, CI, a review, an approval, a
deploy or a sub-agent is pending, starts independent slow work together, and ends
its turn only when nothing is left to do without the result; it never passes a
gate early. This holds for every kind of session: a chat, a sub-agent, a
conductor and its workers, a Bot and its workers, and a cron job.

## Why

- A chat that only waits costs the person the whole wait and then the work that
  could have been done in it, and it finds a problem in a later step that much
  later.
- The change was to be merged only after large real-machine trials showed the
  effect.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/62559#issuecomment-8203435864 --
  Bolin's yes, quoted by an agent, to the question whether this change is theirs.
- https://github.com/kirodotdev/KiroCrew/issues/62106 -- the ruling and its
  limits. An agent wrote the issue for Bolin and says so in it.
