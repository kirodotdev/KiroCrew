# An app backend started while its gateway had no central ceiling keeps its first ceiling

Summary: An app backend spawned while its gateway had no central ceiling keeps the ceiling its first SDK call composed until it restarts; restart the app once the gateway's ceiling comes from the central source again.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

An app backend spawned while its gateway had no central ceiling (a degraded
start with no usable policy cache) keeps the ceiling its first SDK call
composed until it restarts; restart the app once the gateway's ceiling comes
from the central source again.

## Why

- Cache-only mode for those backends would refuse to start apps while the
  gateway is degraded.
- A new child mode would also change what the sandbox shows them.
- The gateway restarting apps would cut them off in the middle of their work.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45442#issuecomment-7316186840 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/45442 -- the issue.
