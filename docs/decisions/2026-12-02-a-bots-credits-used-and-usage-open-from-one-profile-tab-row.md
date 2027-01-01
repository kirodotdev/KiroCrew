# A Bot's Credits used and Usage open from one row on its Profile tab

Summary: A Bot's Credits used and Usage cards leave its Goals tab: its Profile tab has one **Credits used** row with the figure, in its own box under the Memory and Workspace tiles, that opens a page with both cards; what Usage counts is unchanged (supersedes, in part, 2026-12-01-a-bots-goals-tab-shows-its-usage-over-a-period-measured-only.md: its placement only).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-02
Supersedes: 2026-12-01-a-bots-goals-tab-shows-its-usage-over-a-period-measured-only.md (in part: "A Bot's Goals tab has a Usage section right after Credits used", the placement only)

## Decision

A Bot's Credits used and Usage cards are not on its Goals tab: its Profile tab
has one **Credits used** row, in its own box under the Memory and Workspace
tiles, showing the figure, and tapping it opens a page with the Credits used
card and then the Usage card; what Usage counts and how its figures read is
unchanged from the entry this one supersedes.

## Why

- Since bot chat stopped drawing the per-reply model, credits and time line,
  the Goals tab was the only place to see what a Bot spends, and a person
  checking cost does not think to open it.
- Spend is a fact about the Bot itself, like its memory and workspace, not
  about its goals.
- Showing the cards on both tabs was rejected: two copies of one figure to keep
  in step.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46014 -- the maintainer's
  request, which names the entry it supersedes.
