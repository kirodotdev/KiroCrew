# A page's Retry beside a waiting notice hides while the connection banner shows

Summary: Superseded by the 2026-12-24 read-notice entry. While the connection banner shows, a Retry a page draws beside a notice is hidden for as long as that notice shows only "Waiting for your Crew to answer.", and comes back with its card; outside an outage, and beside a notice that keeps its own card, the page is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

While the connection banner says the gateway cannot be reached, a Retry a page
draws beside a notice, outside it, is hidden for as long as that notice shows
only "Waiting for your Crew to answer.", and comes back with the notice's card;
outside an outage, and beside a notice that keeps its own card, the page is
unchanged.

## Why

- The banner already carries the one Retry for the outage; a second Retry
  beside the wait line read as a different action to the blind reader in the
  connection banner's own UX review.
- The notice already decides when it is a wait line; the Retry beside it
  follows that same check, so it hides exactly when the notice does.
- A notice with a fixed sentence of its own keeps its card during an outage, so
  its Retry is explained and stays.
- The earlier design this issue was filed against hid the notices themselves;
  it closed without merging.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/49045#issuecomment-7735418498 --
  the maintainer's ruling and its scope.
- https://github.com/kirodotdev/KiroCrew/issues/49045 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/51042#issuecomment-7612164073 --
  the UX review of the connection banner that flagged the second Retry.
- https://github.com/kirodotdev/KiroCrew/pull/48925 -- the closed design that
  hid the notices.
