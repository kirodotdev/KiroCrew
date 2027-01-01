# A policy minimum version reads a prerelease as its release

Summary: The mandatory update a policy `updates.min_version` imposes compares releases only: a prerelease, nightly or post stamp in either spelling, on the running build or on the floor, reads as its release (`0.12.3rc2` as `0.12.3`), and no channel setting is consulted.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision

The mandatory update that `updates.min_version` in `security_policy.json` imposes
compares releases only: a prerelease, nightly or post stamp in either spelling
(`0.12.3rc2`, `0.12.3.dev5`, `0.12.3.post1`, `0.12.3-insider.2`), on the running build
or on the floor, reads as its release (`0.12.3`), and no channel setting is consulted.

## Why

- A stable build can still carry its candidate's stamp, so ordering `0.12.3rc2` below
  `0.12.3` would leave that build, at exactly the floor, with an update prompt it cannot
  close.
- The semver spelling already read this way, so the wheel and desktop spellings of one
  build get the same answer.
- The release feed's own floor keeps its channel-aware rule; this verdict reads no
  setting the local operator can write.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46023#issuecomment-7349678072 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/46023 -- the issue.
