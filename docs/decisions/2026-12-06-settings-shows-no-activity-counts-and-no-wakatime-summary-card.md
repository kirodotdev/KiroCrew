# Settings shows no activity counts and no WakaTime summary card

Summary: Settings shows no Sessions, Messages, Subagents or Lessons counts, on Overview today and on About after the regroup, and no page shows a WakaTime summary card; the WakaTime report stays at its address and is reached from the WakaTime key in Settings > Secrets (supersedes, for the counts and the WakaTime summary only, the 2026-12-05 entry on how Settings is grouped).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-06
Supersedes: 2026-12-05-settings-is-grouped-by-what-each-page-is-for.md (the counts and the WakaTime summary only)

## Decision

Settings shows no Sessions, Messages, Subagents or Lessons counts: not on
Overview today, and not on About once Overview's health opens there. No page
shows a WakaTime summary card. The WakaTime report itself stays, at the address
the 2026-12-05 entry gives it, and is reached from the WakaTime key in
Settings > Secrets.

Everything else the 2026-12-05 entry decided stays as it was: where each page
sits, that Overview's health opens About and its phone card opens Remote Crew,
that Usage holds the sessions and messages summary, and the WakaTime panel's
address.

## Why

- A user of the dashboard asked for the four count tiles to be removed and for
  the WakaTime card to be hidden.
- The four counts say nothing about whether the install is healthy, and they
  sit between Uptime and the tiles that can show a fault.
- The Usage summary already shows today's sessions and messages and opens the
  full report. Lessons are on Settings > Memory.
- The WakaTime card reads "Not connected" for anyone who has not set WakaTime
  up.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/47987#issuecomment-7451995759 --
  the maintainer's restatement on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/47941 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/47957 -- the pull request that
  removes the four tiles and the card.
