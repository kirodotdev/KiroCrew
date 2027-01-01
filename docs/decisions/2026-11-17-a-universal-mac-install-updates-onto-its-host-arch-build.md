# A universal Mac install updates onto the single-arch build for its host

Summary: An unstamped universal Mac install follows `feed/<channel>/<hostArch>/` on its next update and is offered the matching per-arch DMG (`arm64` on Apple Silicon, also under Rosetta; `x64` on Intel), keeping the universal feed only when the arch cannot be resolved; single-arch installs do not change. An app later moved to a Mac of the other arch needs a reinstall.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-17

## Decision

An unstamped universal Mac install follows `feed/<channel>/<hostArch>/` on its next
update and is offered the matching per-arch DMG as its download link (`arm64` on
Apple Silicon, also when the universal app runs under Rosetta, and `x64` on Intel),
keeps the universal feed when the arch cannot be resolved, and leaves single-arch
installs unchanged.

## Why

- Each update for a user of the default DMG then downloads the one slice their machine
  runs: about 535 MB instead of 940 MB on stable at the time.
- Accepted cost: an app later moved to a Mac of the other arch needs a reinstall.
- Accepted cost: someone on Apple Silicon who needs the x86_64 slice installs the x64
  DMG.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/38151#issuecomment-6944660967 -- the
  maintainer's decision on the issue, which also asks for an `ota-test.yml` leg that
  updates a universal build to an arm64 build.
