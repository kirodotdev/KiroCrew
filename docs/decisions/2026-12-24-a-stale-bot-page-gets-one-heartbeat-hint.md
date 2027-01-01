# A Bot whose page has hand-written fields that go stale gets one Heartbeat hint per page version

Summary: On a Heartbeat, a Bot whose applied page still has hand-written fields that go stale gets one hint to move to a new page version, at most once per version.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-24

## Decision

On a Heartbeat, a Bot whose applied page still has hand-written fields that go stale gets one hint to move to a new page version, at most once per version.

## Why

- Bolin's ruling, quoted from the pull request: "**Q2: yes.** On Heartbeat, a Bot whose page still has hand-written fields that go stale gets one hint to move to the new page version, at most once per version."
- Pages written before refresh scripts went stale between turns, with no word to the Bot that a fold or a script could keep them current.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54907#issuecomment-8013897819 -- Bolin Chen's maintainer decision on Q2.
- https://github.com/kirodotdev/KiroCrew/pull/54907#issuecomment-8020125507 -- the review that asked for the strict book read and the cross-process lock this carries.
