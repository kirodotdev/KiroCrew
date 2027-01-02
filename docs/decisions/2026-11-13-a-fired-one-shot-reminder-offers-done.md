# A fired one-shot reminder's notification offers Done instead of Acknowledge

Summary: A fired one-shot's dashboard notification (an agent job, a script or command, or a reminder only) shows **Done** in place of Acknowledge, which dismisses it without starting anything; recurring schedules, the chat and channels are unchanged, and Snooze is not part of it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-13

## Decision

When a one-shot reminder fires, its notification in the dashboard shows a
**Done** button in place of Acknowledge, and Done dismisses that notification
without starting anything, for a one-time agent job, script or command and
"reminder only" job alike; recurring schedules, the chat and messaging channels
are unchanged; Snooze is not part of this decision.

## Why

- The request was one-click Done and Snooze buttons on reminder notifications,
  so a person does not type "done" or "remind me later".
- Every reminder that fires reaches the dashboard as that notification, and its
  Acknowledge button could only answer that the job no longer exists: a
  one-shot removes itself once it has run.
- Snooze waits for its own design: the reminder no longer exists once it has
  run, so snoozing it needs a way to schedule it again with the same owner and
  permissions the original had.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/35208 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/35208#issuecomment-6860507694 --
  the maintainer decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/35208#issuecomment-7248495902 --
  the maintainer's note that it covers one-time scripts, commands and
  "reminder only" jobs too.
