# The schedules a chat sets for itself are on by default for everyone

Summary: The schedules a chat sets for itself are on by default for everyone, with no setting needed.
Decided by: Zezhen Xu (owner, @CrysisDeu)
Date: 2026-12-26

## Decision

The schedules a chat sets for itself are on by default for everyone, with no
setting needed.

## Why

- Asked on 2026-12-26 whether schedules should be on by default for everyone,
  Zezhen answered: "默认给所有人打开" ("turn it on for everyone by default").
- The reasons he was shown with the question: today nobody can use it; each
  chat's agent gets the tools `schedule`, `list` and `cancel`; cron does not
  change; and nudge can only move once it is on.
- What stays, as he was shown: one way to turn it off, and a policy or a
  profile that forbids cron forbids it too.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60011 -- the change that turns
  schedules on by default.
- Zezhen's restatement of the decision on the pull request that adds this
  entry.
