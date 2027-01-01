# An app update whose new version needs a newer Kiro Crew is not offered

Summary: The App Store does not count, list or offer in Update All an app update whose new version declares a `minKiroCrewVersion` newer than the running Kiro Crew; it shows no separate group for such updates, and row updates stay one at a time.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-07

## Decision

The App Store does not count, list or offer in Update All an app update whose
new version declares a `minKiroCrewVersion` newer than the running Kiro Crew;
it shows no separate group for such updates, and row updates stay one at a
time.

## Why

- The install refuses that version, so offering it only leads to an error and
  makes Update All fail partway.
- The issue asks for such an update not to be counted or listed; the separate
  group was optional.
- Offering an older compatible version needs the catalog to publish every
  version with its minimum Kiro Crew version, which needs a design sign-off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/48667#issuecomment-7489072580 -- the maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/48667 -- the issue.
