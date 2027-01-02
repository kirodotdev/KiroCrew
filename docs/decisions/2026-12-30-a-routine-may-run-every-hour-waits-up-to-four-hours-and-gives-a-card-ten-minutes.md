# A routine of Ask Kiro Crew may run as often as every hour, waits up to four hours for the Mac, and gives a card ten minutes

Summary: A routine of Ask Kiro Crew may run every hour, waits up to four hours while the Mac is busy, locked or asleep instead of being skipped, and gives a card nobody answers ten minutes; a click, a key or a connector step then ends the run as not done, a card for a command or a file edit stays.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

A routine that works in apps may run every hour; when the Mac is busy, locked or asleep at its time it waits up to four hours and then runs instead of being skipped; and a card of it that nobody answers waits ten minutes instead of two, after which a click, a key or a connector step ends the run as not done, while a card for a command or a file edit stays and can be allowed later.

## Why

- The owner answered "都要" (yes to all of them) to a list of points that had both of these. Earlier the same day: "我们不需要这么多人为的workflow去阻碍用户流畅体验" (we do not need so many artificial workflows that get in the way of a smooth experience).
- A routine that was due while the Mac was locked, asleep or busy was skipped, and the work of that day was gone.
- A late yes to a click would press whatever the screen shows by then, so that card does not stay.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63152#issuecomment-8243847125 -- the owner's decision, points 3 and 4.
- https://github.com/kirodotdev/KiroCrew/pull/63152 -- the change it rules on.
