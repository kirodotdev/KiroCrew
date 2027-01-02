# Background titles, tips and suggestions pause for a minute after Kiro's per-user rate limit

Summary: For one minute after Kiro answers with its per-user rate limit, the automatic background title, title refresh, tips and welcome suggestions do not send while they would go to Kiro: the title keeps an unlocked fallback that a later reply replaces, the refresh stays due, and tips and suggestions keep what they show; the user's own turns and a title they ask for are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

For one minute after Kiro answers a request with its per-user rate limit, Kiro Crew's
automatic background one-liners for the chat title, the title refresh, tips and welcome
suggestions do not send while they would go to Kiro. The automatic title shows its
provisional fallback, left unlocked so a later reply names the chat; the title refresh
stays due; tips and suggestions keep what they already show and refresh after the
minute. The user's own turns and their retries, and a title the user asks for, are
unchanged.

## Why

- The limit is per user: every model and every request counts against one allowance, so
  while it is in force those requests would be throttled anyway and only add to the
  user's count.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/40756#issuecomment-7279852477 -- the
  maintainer's decision on the issue.
