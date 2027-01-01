# The crew window offers only Reject on a remote crew's security-rule override card

Summary: On a remote crew's security-rule override card the crew window offers no Approve, keeps Reject, and says the command can be allowed on that crew's own dashboard.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

On a remote crew's security-rule override card the crew window offers no Approve, keeps Reject, and
says the command can be allowed on that crew's own dashboard.

## Why

- The crew answers an override card only with its own allow choices or a rejection, so Approve from
  the window could never land.
- #40603 leaves this window out of its scope, so waiting for it would not fix this.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/40602#issuecomment-7246280483 -- the maintainer's
  ruling.
- https://github.com/kirodotdev/KiroCrew/issues/40602 -- the issue.
