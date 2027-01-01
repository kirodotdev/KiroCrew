# A paused Bot's waiting worker reports are kept over a restart and given after Resume

Summary: The worker reports that wait while a Bot is paused are kept over a restart, and the Bot gets them after Resume. Supersedes the 2026-12-01 pause entry in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-27
Supersedes: 2026-12-01-a-bot-is-paused-and-resumed-from-its-profile-card-with-the-crews-pause.md (in part: "a restart drops the worker reports that were waiting" no longer holds; everything else in that entry is unchanged)

## Decision

The worker reports that wait while a Bot is paused are kept when Kiro Crew restarts, and the Bot gets them after it is resumed.

## Why

- Asked whether the reports of a paused Bot that were not given yet are to be kept over a restart, the maintainer said yes: keep them, and give them after the Bot is resumed.
- The rest of the pause stays as the entry of 2026-12-01 says: until Resume the Bot gets no turn from a report, before a restart and after it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60606#issuecomment-8118772940 -- the maintainer's decision, restated on the pull request that adds this entry. An AI agent posted it from the maintainer's account with their permission; the maintainer did not type it.
- https://github.com/kirodotdev/KiroCrew/pull/59198 -- the change, and https://github.com/kirodotdev/KiroCrew/pull/59198#issuecomment-8099221312, the question it answers.
- https://github.com/kirodotdev/KiroCrew/issues/59109 -- the issue.
